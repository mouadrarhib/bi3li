from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]
BASE = "/api/v1/conversations"
COOKIE = {"Cookie": "bi3li_session=test-session"}
TRUSTED_ORIGIN = {"Origin": "http://test"}


@pytest.fixture
async def history_api():
    db = MagicMock(spec=Session)
    user = UserProfile(id=uuid4(), email="user@example.com", full_name="Test User", is_admin=False)

    def authenticate(_db, token, _ttl):
        if token != "test-session":
            raise InvalidSessionError
        return user

    overrides = {
        get_db: lambda: db,
        get_auth_settings: lambda: AuthSettings(
            _env_file=None, csrf_trusted_origins=["http://test"]
        ),
    }
    with (
        patch.dict(app.dependency_overrides, overrides),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, db, user.id


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", ""), ("GET", "/{id}"), ("GET", "/{id}/messages"), ("POST", "/{id}/read")],
)
async def test_history_endpoints_require_authenticated_session(history_api, method, path):
    client, db, _ = history_api
    response = await client.request(
        method,
        BASE + path.format(id=uuid4()),
        headers=TRUSTED_ORIGIN,
        json={"read_version": 0} if method == "POST" else None,
    )

    assert response.status_code == 401
    db.execute.assert_not_called()
    db.scalar.assert_not_called()


async def test_list_passes_filters_and_default_limit_from_authenticated_request(history_api):
    client, db, user_id = history_api
    account_id, label_id = uuid4(), uuid4()
    with patch(
        "app.conversations.history_service.list_conversation_summaries", return_value=[]
    ) as query:
        response = await client.get(
            BASE,
            headers=COOKIE,
            params={
                "account_id": str(account_id),
                "unread": "false",
                "search": " Example ",
                "label_id": str(label_id),
            },
        )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"items": [], "has_more": False, "next_cursor": None}
    query.assert_called_once_with(
        db,
        user_id=user_id,
        account_id=account_id,
        unread=False,
        search="Example",
        before=None,
        limit=30,
        label_id=label_id,
    )


@pytest.mark.parametrize("params", [{"cursor": "invalid"}, {"limit": "101"}, {"limit": "0"}])
async def test_invalid_pagination_returns_422_before_listing(history_api, params):
    client, db, _ = history_api
    response = await client.get(BASE, headers=COOKIE, params=params)
    assert response.status_code == 422
    db.execute.assert_not_called()


@pytest.mark.parametrize("child", ["", "/messages"])
async def test_detail_and_history_do_not_expose_unowned_conversations(history_api, child):
    client, db, _ = history_api
    db.scalar.return_value = None
    db.execute.return_value.tuples.return_value.one_or_none.return_value = None

    response = await client.get(f"{BASE}/{uuid4()}{child}", headers=COOKIE)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("origin", "matched", "exists", "status"),
    [
        ("http://test", True, True, 204),
        ("http://test", False, True, 409),
        ("http://test", False, False, 404),
        ("http://untrusted", True, True, 403),
    ],
)
async def test_mark_read_uses_csrf_and_owner_scoped_version(
    history_api, origin, matched, exists, status
):
    client, db, user_id = history_api
    conversation_id = uuid4()
    with (
        patch(
            "app.conversations.history_service.clear_unread_if_version_matches",
            return_value=matched,
        ) as update,
        patch("app.conversations.history_service.conversation_exists", return_value=exists),
    ):
        response = await client.post(
            f"{BASE}/{conversation_id}/read",
            headers={**COOKIE, "Origin": origin},
            json={"read_version": 7},
        )

    assert response.status_code == status
    if status == 403:
        update.assert_not_called()
    else:
        update.assert_called_once_with(
            db, user_id=user_id, conversation_id=conversation_id, read_version=7
        )
    if status == 204:
        assert response.content == b""
