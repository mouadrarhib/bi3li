from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.conversations.router import get_media_storage, get_send_settings
from app.conversations.schemas import OutgoingMessage
from app.conversations.service import ConversationNotFound
from app.core.config import AuthSettings, WhatsAppSettings
from app.db.session import get_db
from app.main import app
from app.whatsapp.media import MediaStorage

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.fixture
async def endpoint():
    user = UserProfile(id=uuid4(), email="user@example.com", full_name="Test User", is_admin=False)
    db = Mock(spec=Session)

    def authenticate(_db, token, _idle_timeout):
        if token != "test-session":
            raise InvalidSessionError
        return user

    overrides = {
        get_db: lambda: db,
        get_auth_settings: lambda: AuthSettings(
            _env_file=None, csrf_trusted_origins=["http://test"]
        ),
        get_send_settings: lambda: Mock(spec=WhatsAppSettings),
        get_media_storage: lambda: Mock(spec=MediaStorage),
    }
    with (
        patch.dict(app.dependency_overrides, overrides),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
        patch("app.conversations.router.WhatsAppCloudClient"),
        patch("app.conversations.router.send_text") as send,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, user, send


@pytest.mark.parametrize(
    ("cookie", "origin", "content", "expected"),
    [
        ("", "http://test", "hello", 401),
        ("test-session", "http://other", "hello", 403),
        ("test-session", "http://test", " \t", 422),
        ("test-session", "http://test", "sensitive text\x00", 422),
        ("test-session", "http://test", "x" * 4097, 422),
    ],
)
async def test_requires_session_trusted_origin_and_valid_content(
    endpoint, cookie, origin, content, expected
):
    client, _, send = endpoint
    response = await client.post(
        f"/api/v1/conversations/{uuid4()}/messages",
        headers={
            "Origin": origin,
            "Cookie": f"bi3li_session={cookie}",
            "Idempotency-Key": str(uuid4()),
        },
        json={"content": content},
    )
    assert response.status_code == expected
    assert "sensitive text" not in response.text
    send.assert_not_called()


@pytest.mark.parametrize(
    ("status", "created", "expected"),
    [("sent", True, 201), ("pending", True, 202), ("failed", True, 502), ("read", False, 200)],
)
async def test_sending_passes_authenticated_owner_and_returns_persisted_status(
    endpoint, status, created, expected
):
    client, user, send = endpoint
    conversation_id, key = uuid4(), uuid4()
    send.return_value = (
        OutgoingMessage(
            id=uuid4(),
            conversation_id=conversation_id,
            whatsapp_message_id=None,
            idempotency_key=key,
            status=status,
            message_timestamp=datetime(2026, 12, 28, tzinfo=UTC),
        ),
        created,
    )

    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        headers={
            "Origin": "http://test",
            "Cookie": "bi3li_session=test-session",
            "Idempotency-Key": str(key),
        },
        json={"content": "test text"},
    )

    assert response.status_code == expected
    assert response.json()["status"] == status
    assert response.json()["idempotency_key"] == str(key)
    assert "test text" not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert send.call_args.kwargs == {
        "user_id": user.id,
        "conversation_id": conversation_id,
        "key": key,
        "content": "test text",
    }


async def test_non_owned_conversation_is_not_disclosed(endpoint):
    client, _, send = endpoint
    send.side_effect = ConversationNotFound
    response = await client.post(
        f"/api/v1/conversations/{uuid4()}/messages",
        headers={
            "Origin": "http://test",
            "Cookie": "bi3li_session=test-session",
            "Idempotency-Key": str(uuid4()),
        },
        json={"content": "test text"},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("cookie", "origin", "key_ok", "expected"),
    [
        ("", "http://test", True, 401),
        ("test-session", "http://other", True, 403),
        ("test-session", "http://test", False, 422),
        ("test-session", "http://test", True, 202),
    ],
)
async def test_saved_media_route_uses_session_and_idempotency(
    endpoint, cookie, origin, key_ok, expected
):
    client, user, _ = endpoint
    conversation_id, key, item_id = uuid4(), uuid4(), uuid4()
    with patch("app.conversations.router.send_resource_attachment") as send:
        send.return_value = (
            OutgoingMessage(
                id=uuid4(),
                conversation_id=conversation_id,
                whatsapp_message_id=None,
                idempotency_key=key,
                status="pending",
                message_timestamp=datetime(2026, 12, 28, tzinfo=UTC),
            ),
            True,
        )
        response = await client.post(
            f"/api/v1/conversations/{conversation_id}/messages/resource",
            headers={
                "Origin": origin,
                "Cookie": f"bi3li_session={cookie}",
                **({"Idempotency-Key": str(key)} if key_ok else {}),
            },
            json={"item_id": str(item_id)},
        )

    assert response.status_code == expected
    if expected == 202:
        assert response.json()["status"] == "pending"
        assert send.call_args.kwargs == {
            "user_id": user.id,
            "conversation_id": conversation_id,
            "key": key,
            "item_id": item_id,
        }
    else:
        send.assert_not_called()
