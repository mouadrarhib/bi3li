from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings
from app.auth.models import User, UserSession
from app.auth.security import hash_session_token
from app.auth.service import InvalidSessionError, check_session
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]

ME = "/api/v1/auth/me"
LOGOUT = "/api/v1/auth/logout"
TOKEN = "s" * 43
NOW = datetime(2030, 1, 1, tzinfo=UTC)
ORIGIN = "http://localhost:5173"


@pytest.fixture
def user() -> User:
    return User(
        id=uuid4(),
        email="member@example.com",
        full_name="Example Member",
        is_active=True,
        is_admin=False,
        hashed_password="mock-password-hash",
    )


@pytest.fixture
def session(user: User) -> UserSession:
    return UserSession(
        user_id=user.id,
        token_hash=hash_session_token(TOKEN),
        last_activity_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(hours=1),
    )


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, session: UserSession, user: User) -> MagicMock:
    db = MagicMock(spec=Session)
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (session, user)
    settings = AuthSettings(_env_file=None)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)
    return db


@pytest.fixture
async def client(db: MagicMock) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    with patch("app.auth.service.datetime") as clock:
        clock.now.return_value = NOW
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
            client.cookies.set(SESSION_COOKIE, TOKEN)
            yield client


async def test_me_returns_public_profile_and_records_activity(
    client: httpx.AsyncClient, db: MagicMock, session: UserSession, user: User
) -> None:
    initial_expiry = session.expires_at

    response = await client.get(ME)

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "is_admin": False,
    }
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert session.last_activity_at == NOW
    assert session.expires_at == initial_expiry
    query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE OF user_sessions" in str(query)
    assert list(query.params.values()) == [hash_session_token(TOKEN)]
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize("state", ["valid", "idle", "revoked", "expired"])
async def test_passive_session_checks_never_refresh_activity(db, session, user, state):
    if state == "idle":
        session.last_activity_at = NOW - timedelta(minutes=30)
    elif state == "revoked":
        session.revoked_at = NOW
    elif state == "expired":
        session.expires_at = NOW
    last_activity = session.last_activity_at

    with patch("app.auth.service.datetime") as clock:
        clock.now.return_value = NOW
        if state == "valid":
            user_id, deadline = check_session(db, TOKEN, idle_timeout_seconds=1800)
            assert user_id == user.id
            assert deadline == last_activity + timedelta(minutes=30)
        else:
            with pytest.raises(InvalidSessionError):
                check_session(db, TOKEN, idle_timeout_seconds=1800)

    assert session.last_activity_at == last_activity
    query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE" not in str(query)


@pytest.mark.parametrize(
    "state",
    ["missing", "malformed", "unknown", "idle", "expired", "revoked", "inactive"],
)
async def test_me_rejects_invalid_sessions_without_refreshing_activity(
    client: httpx.AsyncClient,
    db: MagicMock,
    session: UserSession,
    user: User,
    state: str,
) -> None:
    if state == "missing":
        client.cookies.clear()
        client.cookies.set("login_challenge", TOKEN)
    elif state == "malformed":
        client.cookies.set(SESSION_COOKIE, "invalid")
    elif state == "unknown":
        db.execute.return_value.tuples.return_value.one_or_none.return_value = None
    elif state == "idle":
        session.last_activity_at = NOW - timedelta(minutes=30)
    elif state == "expired":
        session.expires_at = NOW
    elif state == "revoked":
        session.revoked_at = NOW - timedelta(seconds=1)
    else:
        user.is_active = False
    initial_activity = session.last_activity_at

    response = await client.get(ME)

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required"}
    assert session.last_activity_at == initial_activity
    if state in {"missing", "malformed"}:
        db.execute.assert_not_called()


async def test_logout_revokes_session_and_clears_cookie(
    client: httpx.AsyncClient, db: MagicMock, session: UserSession
) -> None:
    response = await client.post(LOGOUT, headers={"Origin": ORIGIN})

    assert response.status_code == 204
    assert response.content == b""
    (cookie,) = response.headers.get_list("set-cookie")
    assert f'{SESSION_COOKIE}=""' in cookie and "Max-Age=0" in cookie
    assert "Path=/" in cookie
    assert session.revoked_at == session.last_activity_at == NOW
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)

    client.cookies.set(SESSION_COOKIE, TOKEN)
    assert (await client.get(ME)).status_code == 401


@pytest.mark.parametrize("origin", [None, "null", "https://untrusted.example"])
async def test_logout_rejects_csrf_before_touching_session(
    client: httpx.AsyncClient,
    db: MagicMock,
    session: UserSession,
    origin: str | None,
) -> None:
    headers = {} if origin is None else {"Origin": origin}

    response = await client.post(LOGOUT, headers=headers)

    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert session.revoked_at is None
    db.execute.assert_not_called()


@pytest.mark.parametrize("path", ["/login", "/mfa/setup", "/mfa/verify"])
async def test_other_auth_writes_require_trusted_origin(
    client: httpx.AsyncClient, db: MagicMock, path: str
) -> None:
    response = await client.post(f"/api/v1/auth{path}")

    assert response.status_code == 403
    db.begin.assert_not_called()


async def test_production_requires_explicit_origin_and_forces_secure_cookie(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AuthSettings(_env_file=None, environment="production", cookie_secure=False)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)

    rejected = await client.post(LOGOUT, headers={"Origin": ORIGIN})
    settings.csrf_trusted_origins = ["https://app.example.com"]
    allowed = await client.post(LOGOUT, headers={"Origin": "https://app.example.com"})

    assert rejected.status_code == 403
    assert allowed.status_code == 204
    assert "Secure" in allowed.headers["set-cookie"]
