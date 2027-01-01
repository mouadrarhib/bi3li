from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app
from app.whatsapp.models import WhatsAppAccount

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


@pytest.mark.parametrize(
    ("token", "database_error", "status"),
    [("valid", False, 200), (None, False, 401), ("valid", True, 503)],
)
async def test_accounts_are_owner_scoped_and_return_only_safe_fields(token, database_error, status):
    user = UserProfile(id=uuid4(), email="user@example.com", full_name="Test User")
    other_user = uuid4()
    accounts_by_owner = {
        user.id: [
            WhatsAppAccount(
                id=uuid4(),
                user_id=user.id,
                phone_number="12025550100",
                display_name="Test number",
                is_active=active,
                waba_id="123",
                phone_number_id="456",
                provider="meta" if active else "gowa",
            )
            for active in (True, False)
        ],
        other_user: [
            WhatsAppAccount(
                id=uuid4(),
                user_id=other_user,
                phone_number="12025550101",
                display_name="Other user",
                is_active=True,
            )
        ],
    }

    def authenticate(_db, cookie, _ttl):
        if cookie != "valid":
            raise InvalidSessionError
        return user

    def scalars(statement):
        if database_error:
            raise SQLAlchemyError("private database detail")
        sql = str(statement)
        assert "WHERE whatsapp_accounts.user_id = " in sql
        assert "JOIN" not in sql
        (owner,) = statement.compile().params.values()
        return Mock(all=Mock(return_value=accounts_by_owner[owner]))

    db = Mock(spec=Session)
    db.scalars.side_effect = scalars
    overrides = {
        get_db: lambda: db,
        get_auth_settings: lambda: AuthSettings(_env_file=None),
    }
    with (
        patch.dict(app.dependency_overrides, overrides),
        patch("app.auth.dependencies.authenticate_session", side_effect=authenticate),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"Cookie": f"bi3li_session={token}"} if token else {}
            response = await client.get("/api/v1/whatsapp/accounts", headers=headers)

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    if status == 200:
        assert response.json() == [
            {
                "id": str(account.id),
                "phone_number": account.phone_number,
                "display_name": account.display_name,
                "is_active": account.is_active,
                "provider": account.provider,
            }
            for account in accounts_by_owner[user.id]
        ]
    elif status == 401:
        db.scalars.assert_not_called()
    else:
        assert "private database detail" not in response.text
