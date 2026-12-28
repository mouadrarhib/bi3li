from base64 import b64decode
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pyotp
import pytest
import qrcode
from cryptography.fernet import Fernet
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.models import LoginChallenge, MFAFactor, TrustedBrowser, User, UserSession
from app.auth.security import (
    hash_challenge_token,
    hash_recovery_code,
    hash_session_token,
    hash_trusted_browser_token,
    is_auth_token,
)
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]

SETUP = "/api/v1/auth/mfa/setup"
VERIFY = "/api/v1/auth/mfa/verify"
TOKEN = "x" * 43  # Synthetic cookie value used only with the mock database.
NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def key() -> bytes:
    return Fernet.generate_key()


@pytest.fixture
def user() -> User:
    return User(id=uuid4(), email="member@example.com", is_active=True)


@pytest.fixture
def challenge(user: User) -> LoginChallenge:
    return LoginChallenge(
        user_id=user.id,
        token_hash=hash_challenge_token(TOKEN),
        expires_at=NOW + timedelta(minutes=5),
        attempts=0,
    )


@pytest.fixture
def db(
    monkeypatch: pytest.MonkeyPatch,
    key: bytes,
    challenge: LoginChallenge,
    user: User,
) -> MagicMock:
    db = MagicMock(spec=Session)
    db.execute.return_value.scalar_one_or_none.return_value = user.id
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (
        challenge,
        user,
    )
    db.scalar.return_value = None
    settings = AuthSettings(_env_file=None, mfa_encryption_key=key.decode("ascii"))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)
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
            client.cookies.set("login_challenge", TOKEN, path="/api/v1/auth")
            yield client


@pytest.fixture
def totp() -> pyotp.TOTP:
    return pyotp.TOTP(pyotp.random_base32())


@pytest.fixture
def factor(db: MagicMock, key: bytes, user: User, totp: pyotp.TOTP) -> MFAFactor:
    encrypted = Fernet(key).encrypt(totp.secret.encode("ascii")).decode("ascii")
    factor = MFAFactor(user_id=user.id, encrypted_secret=encrypted, is_enabled=False)
    db.scalar.return_value = factor
    return factor


async def test_setup_returns_local_png_and_stores_only_ciphertext(
    client: httpx.AsyncClient, db: MagicMock, key: bytes, user: User
) -> None:
    with patch("app.auth.security.qrcode.make", wraps=qrcode.make) as make_qr:
        response = await client.post(SETUP)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert b64decode(response.json()["qr_code_base64"]).startswith(b"\x89PNG\r\n\x1a\n")
    factor = db.add.call_args.args[0]
    assert isinstance(factor, MFAFactor)
    assert factor.user_id == user.id
    assert not factor.is_enabled
    secret = Fernet(key).decrypt(factor.encrypted_secret.encode("ascii")).decode("ascii")
    assert secret not in response.text
    assert "issuer=Bi3Li" in make_qr.call_args.args[0]
    locked_query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE OF login_challenges" in str(locked_query)
    owner_query = db.execute.call_args_list[0].args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE OF users" in str(owner_query)
    assert hash_challenge_token(TOKEN) in locked_query.params.values()


@pytest.mark.parametrize("enabled", [False, True])
async def test_setup_reuses_pending_factor_but_never_exposes_enabled_factor(
    client: httpx.AsyncClient,
    db: MagicMock,
    factor: MFAFactor,
    user: User,
    totp: pyotp.TOTP,
    enabled: bool,
) -> None:
    factor.is_enabled = enabled

    with patch(
        "app.auth.service.create_totp_qr_code", return_value="mock-pending-qr"
    ) as make_qr:
        response = await client.post(SETUP)

    assert response.status_code == (409 if enabled else 200)
    db.add.assert_not_called()
    if enabled:
        make_qr.assert_not_called()
        assert "qr_code_base64" not in response.json()
    else:
        make_qr.assert_called_once_with(totp.secret, user.email)


@pytest.mark.parametrize(("enabled", "remember"), [(False, True), (True, False)])
async def test_verify_enables_factor_consumes_challenge_and_creates_session(
    client: httpx.AsyncClient,
    db: MagicMock,
    factor: MFAFactor,
    challenge: LoginChallenge,
    totp: pyotp.TOTP,
    enabled: bool,
    remember: bool,
) -> None:
    factor.is_enabled = enabled
    initial_verified_at = NOW - timedelta(days=1) if enabled else None
    factor.verified_at = initial_verified_at
    if enabled:
        factor.last_used_time_step = totp.timecode(NOW) - 1

    payload = {"code": totp.at(NOW)}
    if remember:
        payload["remember_browser"] = True
    response = await client.post(VERIFY, json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "authenticated"
    if enabled:
        assert "recovery_codes" not in body
        db.add_all.assert_not_called()
    else:
        assert len(set(body["recovery_codes"])) == 6
        stored = db.add_all.call_args.args[0]
        assert [row.code_hash for row in stored] == [
            hash_recovery_code(code) for code in body["recovery_codes"]
        ]
    assert response.headers["cache-control"] == "no-store"
    challenge_header, session_header, *browser_headers = response.headers.get_list("set-cookie")
    assert 'login_challenge=""' in challenge_header and "Max-Age=0" in challenge_header
    cookie = SimpleCookie(session_header)["bi3li_session"]
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["path"] == "/" and cookie["samesite"] == "lax"
    assert cookie["max-age"] == "43200"
    assert is_auth_token(cookie.value) and cookie.value != TOKEN
    assert cookie.value not in response.text

    session_write, *browser_writes = db.add.call_args_list
    created_session = session_write.args[0]
    assert isinstance(created_session, UserSession)
    assert created_session.user_id == challenge.user_id
    assert created_session.token_hash == hash_session_token(cookie.value)
    assert created_session.expires_at == NOW + timedelta(hours=12)
    assert created_session.created_at == created_session.last_activity_at == NOW
    assert created_session.revoked_at is None
    assert created_session.mfa_verified_at == NOW
    if remember:
        (browser_header,) = browser_headers
        browser_cookie = SimpleCookie(browser_header)["bi3li_trusted_browser"]
        assert browser_cookie["httponly"] and browser_cookie["secure"]
        assert browser_cookie["samesite"] == "lax"
        assert int(browser_cookie["max-age"]) > 0
        (browser_write,) = browser_writes
        browser = browser_write.args[0]
        assert isinstance(browser, TrustedBrowser)
        assert browser.user_id == challenge.user_id
        assert browser.token_hash == hash_trusted_browser_token(browser_cookie.value)
        assert browser_cookie.value not in response.text
        assert browser.created_at == browser.last_used_at == NOW
    else:
        assert not browser_headers and not browser_writes
    assert factor.is_enabled
    assert factor.verified_at == (initial_verified_at or NOW)
    assert factor.last_used_time_step == totp.timecode(NOW)
    assert challenge.attempts == 1
    assert challenge.consumed_at == NOW
    db.begin.assert_called_once_with()
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


async def test_verify_does_not_issue_session_cookie_if_commit_fails(
    db: MagicMock, factor: MFAFactor, totp: pyotp.TOTP, caplog: pytest.LogCaptureFixture
) -> None:
    sensitive_detail = "sensitive test database detail"
    db.begin.return_value.__exit__.side_effect = SQLAlchemyError(sensitive_detail)
    transport = httpx.ASGITransport(app=app)

    with patch("app.auth.service.datetime") as clock:
        clock.now.return_value = NOW
        async with httpx.AsyncClient(
            transport=transport,
            base_url="https://test",
            headers={"Origin": "http://localhost:5173"},
        ) as client:
            client.cookies.set("login_challenge", TOKEN)
            response = await client.post(VERIFY, json={"code": totp.at(NOW)})

    assert response.status_code == 500
    assert response.json() == {"detail": "Authentication request failed"}
    assert response.headers["cache-control"] == "no-store"
    assert sensitive_detail not in caplog.text
    assert "set-cookie" not in response.headers
    db.add.assert_called_once()


@pytest.mark.parametrize("state", ["expired", "consumed", "missing", "invalid", "unknown"])
async def test_verify_rejects_unusable_challenges(
    client: httpx.AsyncClient, db: MagicMock, challenge: LoginChallenge, state: str
) -> None:
    if state == "expired":
        challenge.expires_at = NOW
    elif state == "consumed":
        challenge.consumed_at = NOW
    elif state == "missing":
        client.cookies.clear()
    elif state == "invalid":
        client.cookies.set("login_challenge", "invalid", path="/api/v1/auth")
    else:
        db.execute.return_value.tuples.return_value.one_or_none.return_value = None

    response = await client.post(VERIFY, json={"code": "123456"})

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid login challenge"}
    db.scalar.assert_not_called()
    assert challenge.attempts == 0
    if state in {"missing", "invalid"}:
        db.execute.assert_not_called()


async def test_verify_counts_replayed_code_without_consuming_new_challenge(
    client: httpx.AsyncClient,
    db: MagicMock,
    factor: MFAFactor,
    challenge: LoginChallenge,
    totp: pyotp.TOTP,
) -> None:
    factor.is_enabled = True
    factor.last_used_time_step = totp.timecode(NOW)

    response = await client.post(VERIFY, json={"code": totp.at(NOW)})

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid verification code"}
    assert challenge.attempts == 1
    assert challenge.consumed_at is None
    assert factor.last_used_time_step == totp.timecode(NOW)
    db.add.assert_not_called()
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


async def test_verify_counts_invalid_codes_and_blocks_sixth_attempt(
    client: httpx.AsyncClient,
    db: MagicMock,
    factor: MFAFactor,
    challenge: LoginChallenge,
    totp: pyotp.TOTP,
) -> None:
    wrong_code = f"{(int(totp.at(NOW)) + 1) % 1_000_000:06d}"

    responses = [await client.post(VERIFY, json={"code": wrong_code}) for _ in range(5)]
    blocked = await client.post(VERIFY, json={"code": totp.at(NOW)})

    assert all(response.status_code == 401 for response in responses)
    assert blocked.status_code == 429
    assert challenge.attempts == 5
    assert challenge.consumed_at is None
    assert not factor.is_enabled
    assert db.scalar.call_count == 5
    db.add.assert_not_called()


async def test_malformed_code_is_not_echoed(client: httpx.AsyncClient, db: MagicMock) -> None:
    code = "invalid-sensitive-input"

    response = await client.post(VERIFY, json={"code": code})

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid MFA request"}
    assert code not in response.text
    db.execute.assert_not_called()


@pytest.mark.parametrize("configured_key", [None, "not-a-valid-fernet-key"])
async def test_mfa_fails_closed_without_a_usable_encryption_key(
    client: httpx.AsyncClient,
    db: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    configured_key: str | None,
) -> None:
    settings = AuthSettings(_env_file=None, mfa_encryption_key=configured_key)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)

    response = await client.post(SETUP)

    assert response.status_code == 503
    assert response.json() == {"detail": "MFA unavailable"}
    db.execute.assert_not_called()
