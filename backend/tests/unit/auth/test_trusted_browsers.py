from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.models import LoginChallenge, MFAFactor, TrustedBrowser, User, UserSession
from app.auth.security import hash_session_token, hash_trusted_browser_token
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]

AUTH = "/api/v1/auth"
TOKEN = "t" * 43
SESSION = "s" * 43
NOW = datetime(2030, 1, 1, tzinfo=UTC)
CREDENTIALS = {"email": "member@example.com", "password": "test passphrase"}


@pytest.fixture
def user() -> User:
    return User(id=uuid4(), hashed_password="test-hash", is_active=True)


@pytest.fixture
def browser(user: User) -> TrustedBrowser:
    return TrustedBrowser(user_id=user.id, token_hash=hash_trusted_browser_token(TOKEN))


@pytest.fixture
def session(user: User) -> UserSession:
    return UserSession(
        user_id=user.id,
        last_activity_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(hours=1),
    )


@pytest.fixture
def db(
    monkeypatch: pytest.MonkeyPatch, user: User, session: UserSession
) -> MagicMock:
    db = MagicMock(spec=Session)
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (session, user)
    settings = AuthSettings(_env_file=None, login_rate_limit_attempts=5)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)
    monkeypatch.setattr("app.auth.dependencies.reserve_auth_attempt", MagicMock(return_value=0))
    return db


@pytest.fixture
async def client(db: MagicMock) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    with patch("app.auth.service.datetime") as clock:
        clock.now.return_value = NOW
        async with httpx.AsyncClient(
            transport=transport,
            base_url="https://test",
            headers={"Origin": "http://localhost:5173"},
        ) as client:
            client.cookies.set("bi3li_trusted_browser", TOKEN, path=AUTH)
            yield client


async def test_trusted_login_rotates_cookie_and_rejects_old_token(
    client: httpx.AsyncClient, db: MagicMock, user: User, browser: TrustedBrowser
) -> None:
    factor = MFAFactor(is_enabled=True)
    db.scalar.side_effect = [user, user, factor, browser, user, user, factor, None]

    with patch("app.auth.service.verify_password", return_value=True) as verify:
        response = await client.post(f"{AUTH}/login", json=CREDENTIALS)
        headers = {"Cookie": f"bi3li_trusted_browser={TOKEN}"}
        replay = await client.post(f"{AUTH}/login", json=CREDENTIALS, headers=headers)

    assert response.status_code == 200
    assert response.json() == {"status": "authenticated"}
    cleared_challenge, session_header, browser_header = response.headers.get_list("set-cookie")
    assert "login_challenge" in cleared_challenge and "Max-Age=0" in cleared_challenge
    browser_cookie = SimpleCookie(browser_header)["bi3li_trusted_browser"]
    assert browser_cookie.value != TOKEN
    assert int(browser_cookie["max-age"]) > 0
    assert browser_cookie["secure"] and browser_cookie["httponly"]
    assert browser_cookie["samesite"] == "lax" and browser_cookie["path"] == AUTH
    assert browser.token_hash == hash_trusted_browser_token(browser_cookie.value)
    assert browser.last_used_at == NOW
    assert verify.call_count == 2
    session_record, challenge_record = [call.args[0] for call in db.add.call_args_list]
    assert isinstance(session_record, UserSession)
    session_cookie = SimpleCookie(session_header)["bi3li_session"]
    assert session_record.token_hash == hash_session_token(session_cookie.value)
    assert session_record.mfa_verified_at is None
    assert session_record.expires_at == NOW + timedelta(hours=12)
    assert isinstance(challenge_record, LoginChallenge)
    assert replay.json() == {"status": "mfa_required"}


@pytest.mark.parametrize("state", ["malformed", "unknown", "revoked", "different-user"])
async def test_untrusted_cookie_falls_back_to_mfa(
    client: httpx.AsyncClient, db: MagicMock, user: User, browser: TrustedBrowser, state: str
) -> None:
    token = TOKEN
    factor = MFAFactor(is_enabled=True)
    if state == "malformed":
        token = "!"
        db.scalar.side_effect = [user, factor]
    else:
        if state == "revoked":
            browser.revoked_at = NOW
        elif state == "different-user":
            browser.user_id = uuid4()
        else:
            browser.token_hash = hash_trusted_browser_token("x" * 43)

        def lookup_browser(statement):
            query = statement.compile(dialect=postgresql.dialect())
            assert "revoked_at IS NULL" in str(query)
            assert "FOR UPDATE" in str(query)
            assert query.params == {
                "user_id_1": user.id,
                "token_hash_1": hash_trusted_browser_token(token),
            }
            if (
                browser.user_id == user.id
                and browser.revoked_at is None
                and browser.token_hash == query.params["token_hash_1"]
            ):
                return browser
            return None

        pending = iter([user, user, factor])
        db.scalar.side_effect = lambda statement: next(pending, None) or lookup_browser(statement)

    with patch("app.auth.service.verify_password", return_value=True):
        response = await client.post(
            f"{AUTH}/login",
            json=CREDENTIALS,
            headers={"Cookie": f"bi3li_trusted_browser={token}"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "mfa_required"}
    (row,) = db.add.call_args.args
    assert isinstance(row, LoginChallenge)
    (cookie,) = response.headers.get_list("set-cookie")
    assert cookie.startswith("login_challenge=")


async def test_trusted_browser_cannot_replace_password(
    client: httpx.AsyncClient, db: MagicMock, user: User
) -> None:
    db.scalar.return_value = user

    with patch("app.auth.service.verify_password", return_value=False):
        response = await client.post(f"{AUTH}/login", json=CREDENTIALS)

    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    db.scalar.assert_called_once()
    db.add.assert_not_called()


@pytest.mark.parametrize("change", ["password", "inactive"])
async def test_trusted_login_rechecks_account_under_user_lock(
    client: httpx.AsyncClient, db: MagicMock, user: User, change: str
) -> None:
    locked_user = User(
        id=user.id,
        hashed_password="changed-test-hash" if change == "password" else user.hashed_password,
        is_active=change != "inactive",
    )
    db.scalar.side_effect = [user, locked_user]

    with patch("app.auth.service.verify_password", return_value=True):
        response = await client.post(f"{AUTH}/login", json=CREDENTIALS)

    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert "FOR UPDATE" in str(db.scalar.call_args.args[0].compile())
    db.add.assert_not_called()


async def test_trusted_browser_cookie_is_not_a_session(
    client: httpx.AsyncClient, db: MagicMock
) -> None:
    response = await client.get(f"{AUTH}/me")

    assert response.status_code == 401
    db.execute.assert_not_called()


@pytest.mark.parametrize("forget", [False, True])
async def test_logout_preserves_trust_unless_asked_to_forget(
    client: httpx.AsyncClient, db: MagicMock, user: User, session: UserSession, forget: bool
) -> None:
    client.cookies.set("bi3li_session", SESSION)

    response = await client.post(f"{AUTH}/logout", json={"forget_browser": forget})

    assert response.status_code == 204
    assert session.revoked_at == NOW
    cookies = SimpleCookie("\n".join(response.headers.get_list("set-cookie")))
    assert cookies["bi3li_session"]["max-age"] == "0"
    if forget:
        assert cookies["bi3li_trusted_browser"]["max-age"] == "0"
        update = db.execute.call_args.args[0].compile()
        assert set(update.params.values()) == {user.id, hash_trusted_browser_token(TOKEN), NOW}
    else:
        assert "bi3li_trusted_browser" not in cookies
        db.execute.assert_called_once()


@pytest.mark.parametrize(
    ("mfa_age", "status"), [(None, 403), (300, 403), (60, 204)],
    ids=["trusted-login", "stale-mfa", "recent-mfa"],
)
async def test_revoke_all_requires_recent_mfa_in_current_session(
    client: httpx.AsyncClient,
    db: MagicMock,
    user: User,
    session: UserSession,
    mfa_age: int | None,
    status: int,
) -> None:
    session.mfa_verified_at = NOW - timedelta(seconds=mfa_age) if mfa_age is not None else None
    client.cookies.set("bi3li_session", SESSION)
    db.scalar.return_value = user

    response = await client.post(f"{AUTH}/trusted-browsers/revoke-all")

    assert response.status_code == status
    assert session.revoked_at is None
    if status == 204:
        update = db.execute.call_args.args[0].compile()
        assert "UPDATE trusted_browsers" in str(update)
        assert set(update.params.values()) == {user.id, NOW}
        assert SimpleCookie(response.headers["set-cookie"])["bi3li_trusted_browser"]["max-age"] == "0"
    else:
        assert response.json() == {"detail": "Recent MFA required"}
        db.scalar.assert_not_called()
        assert db.execute.call_count == 2
