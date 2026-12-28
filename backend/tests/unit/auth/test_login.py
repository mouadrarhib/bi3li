from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.cookies import SimpleCookie
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.models import LoginChallenge, MFAFactor, User
from app.auth.router import MAX_AUTH_BODY_BYTES
from app.auth.security import DUMMY_PASSWORD_HASH
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.parametrize("anyio_backend", ["asyncio"]),
]

LOGIN_PATH = "/api/v1/auth/login"
TEST_CREDENTIALS = {"email": " User@EXAMPLE.COM ", "password": "test passphrase"}
ORIGIN = {"Origin": "http://localhost:5173"}


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    session = MagicMock(spec=Session)
    settings = AuthSettings(
        _env_file=None,
        challenge_ttl_seconds=240,
        cookie_secure=True,
        login_rate_limit_attempts=2,
        login_rate_limit_window_seconds=60,
    )
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: session)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)
    monkeypatch.setattr("app.auth.dependencies.reserve_auth_attempt", MagicMock(return_value=0))
    return session


@pytest.mark.parametrize(
    ("enabled", "status"),
    [(None, "mfa_setup_required"), (False, "mfa_setup_required"), (True, "mfa_required")],
)
async def test_login_creates_challenge_without_a_session(
    db: MagicMock, enabled: bool | None, status: str
) -> None:
    user = User(id=uuid4(), hashed_password="test-hash", is_active=True)
    factor = MFAFactor(is_enabled=enabled) if enabled is not None else None
    db.scalar.side_effect = [user, factor]
    token = "mock-challenge-token"
    transport = httpx.ASGITransport(app=app)
    before = datetime.now(UTC)

    with (
        patch("app.auth.service.verify_password", return_value=True) as verify,
        patch("app.auth.service.generate_challenge_token", return_value=token),
    ):
        async with httpx.AsyncClient(
            transport=transport, base_url="https://test", headers=ORIGIN
        ) as client:
            response = await client.post(LOGIN_PATH, json=TEST_CREDENTIALS)

    assert response.status_code == 200
    assert response.json() == {"status": status}
    assert response.headers["cache-control"] == "no-store"
    (cookie_header,) = response.headers.get_list("set-cookie")
    cookie = SimpleCookie(cookie_header)["login_challenge"]
    assert cookie.value == token
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["samesite"] == "lax"
    assert cookie["max-age"] == "240"
    assert cookie["path"] == "/api/v1/auth"
    assert not cookie["domain"]
    verify.assert_called_once_with(TEST_CREDENTIALS["password"], user.hashed_password)
    user_query = db.scalar.call_args_list[0].args[0]
    assert user_query.compile().params == {"email_1": "user@example.com"}
    db.add.assert_called_once()
    (challenge,) = db.add.call_args.args
    assert isinstance(challenge, LoginChallenge)
    assert challenge.user_id == user.id
    assert challenge.token_hash == sha256(token.encode()).hexdigest()
    assert challenge.consumed_at is None
    ttl = timedelta(seconds=240)
    assert before + ttl <= challenge.expires_at <= datetime.now(UTC) + ttl
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize(
    ("account_active", "password_valid"),
    [(None, False), (True, False), (False, True)],
    ids=["unknown-email", "wrong-password", "inactive-account"],
)
async def test_login_rejects_invalid_credentials(
    db: MagicMock, account_active: bool | None, password_valid: bool
) -> None:
    user = (
        User(id=uuid4(), hashed_password="test-hash", is_active=account_active)
        if account_active is not None
        else None
    )
    db.scalar.return_value = user
    transport = httpx.ASGITransport(app=app)

    with patch("app.auth.service.verify_password", return_value=password_valid) as verify:
        async with httpx.AsyncClient(
            transport=transport, base_url="https://test", headers=ORIGIN
        ) as client:
            response = await client.post(LOGIN_PATH, json=TEST_CREDENTIALS)

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid credentials"}
    assert "set-cookie" not in response.headers
    expected_hash = user.hashed_password if user else DUMMY_PASSWORD_HASH
    verify.assert_called_once_with(TEST_CREDENTIALS["password"], expected_hash)
    db.add.assert_not_called()


async def test_login_rate_limits_before_querying_and_resets_after_window(db: MagicMock) -> None:
    db.scalar.return_value = None
    transport = httpx.ASGITransport(app=app)

    with (
        patch(
            "app.auth.dependencies.reserve_auth_attempt", side_effect=[0, 0, 58, 0]
        ) as reserve,
        patch("app.auth.service.verify_password", return_value=False) as verify,
    ):
        async with httpx.AsyncClient(
            transport=transport, base_url="https://test", headers=ORIGIN
        ) as client:
            responses = [
                await client.post(LOGIN_PATH, json=TEST_CREDENTIALS) for _ in range(4)
            ]

    assert [response.status_code for response in responses] == [401, 401, 429, 401]
    assert responses[2].headers["retry-after"] == "58"
    assert "set-cookie" not in responses[2].headers
    assert db.scalar.call_count == verify.call_count == 3
    assert reserve.call_count == 4
    reserve.assert_called_with(db, "login", "127.0.0.1", 2, 60)
    db.add.assert_not_called()


async def test_login_validation_does_not_echo_secrets(db: MagicMock) -> None:
    password = "test-password-that-must-not-appear" * 5
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport, base_url="https://test", headers=ORIGIN
    ) as client:
        response = await client.post(
            LOGIN_PATH, json={"email": "broken", "password": password}
        )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid login request"}
    assert password not in response.text
    db.scalar.assert_not_called()


async def test_login_rejects_password_with_unpaired_surrogate(db: MagicMock) -> None:
    transport = httpx.ASGITransport(app=app)
    body = b'{"email":"member@example.com","password":"not-utf8-\\ud800"}'

    async with httpx.AsyncClient(
        transport=transport, base_url="https://test", headers=ORIGIN
    ) as client:
        response = await client.post(
            LOGIN_PATH, content=body, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid login request"}
    db.begin.assert_not_called()


@pytest.mark.parametrize(("padding", "status"), [(0, 401), (1, 413)])
async def test_login_bounds_streamed_body(
    db: MagicMock, padding: int, status: int
) -> None:
    db.scalar.return_value = None
    transport = httpx.ASGITransport(app=app)
    json_body = b'{"email":"member@example.com","password":"test passphrase"}'

    async def upload() -> AsyncIterator[bytes]:
        yield json_body
        yield b" " * (MAX_AUTH_BODY_BYTES - len(json_body) + padding)

    with patch("app.auth.service.verify_password", return_value=False) as verify:
        async with httpx.AsyncClient(
            transport=transport, base_url="https://test", headers=ORIGIN
        ) as client:
            response = await client.post(
                LOGIN_PATH, content=upload(), headers={"Content-Type": "application/json"}
            )

    assert response.status_code == status
    if status == 413:
        assert response.json() == {"detail": "Authentication request too large"}
        assert response.headers["cache-control"] == "no-store"
        db.begin.assert_not_called()
        verify.assert_not_called()
    else:
        verify.assert_called_once()
