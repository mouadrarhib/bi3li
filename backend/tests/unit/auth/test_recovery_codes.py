from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from re import fullmatch
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pyotp
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.auth.dependencies import get_auth_settings
from app.auth.models import LoginChallenge, MFAFactor, User, UserSession
from app.auth.security import generate_recovery_codes, hash_recovery_code
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]

AUTH = "/api/v1/auth"
RECOVER = f"{AUTH}/mfa/recover"
REGENERATE = f"{AUTH}/mfa/recovery-codes/regenerate"
TOKEN = "r" * 43
NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def key() -> bytes:
    return Fernet.generate_key()


@pytest.fixture
def user() -> User:
    return User(id=uuid4(), email="member@example.com", is_active=True)


@pytest.fixture
def challenge() -> LoginChallenge:
    return LoginChallenge(expires_at=NOW + timedelta(minutes=5), attempts=0)


@pytest.fixture
def db(
    monkeypatch: pytest.MonkeyPatch, key: bytes, user: User, challenge: LoginChallenge
) -> MagicMock:
    db = MagicMock(spec=Session)
    db.execute.return_value.scalar_one_or_none.return_value = user.id
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (challenge, user)
    db.scalar.return_value = MFAFactor(is_enabled=True)
    settings = AuthSettings(_env_file=None, mfa_encryption_key=key.decode("ascii"))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_auth_settings, lambda: settings)
    monkeypatch.setattr("app.auth.dependencies.reserve_auth_attempt", MagicMock(return_value=0))
    return db


@pytest.fixture
async def client(db: MagicMock) -> AsyncIterator[httpx.AsyncClient]:
    with patch("app.auth.service.datetime") as clock:
        clock.now.return_value = NOW
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://test",
            headers={"Origin": "http://localhost:5173"},
        ) as client:
            client.cookies.set("login_challenge", TOKEN, path=AUTH)
            yield client


async def test_recovery_codes_are_distinct_formatted_and_hashed() -> None:
    codes = generate_recovery_codes()

    assert len(set(codes)) == 6
    assert all(fullmatch(r"[A-Z2-7]{4}(?:-[A-Z2-7]{4}){3}", code) for code in codes)
    hashes = {hash_recovery_code(code) for code in codes}
    assert len(hashes) == 6 and not hashes.intersection(codes)
    assert all(fullmatch(r"[0-9a-f]{64}", digest) for digest in hashes)


async def test_recover_consumes_code_once_and_issues_only_restricted_challenge(
    client: httpx.AsyncClient, db: MagicMock, user: User, challenge: LoginChallenge
) -> None:
    db.execute.return_value.scalar_one_or_none.side_effect = [user.id, uuid4(), user.id, None]
    code = generate_recovery_codes()[0]

    response = await client.post(RECOVER, json={"code": code.lower()})
    replacement = db.add.call_args.args[0]
    new_password_challenge = LoginChallenge(expires_at=replacement.expires_at, attempts=0)
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (
        new_password_challenge, user
    )
    replay = await client.post(RECOVER, json={"code": code})

    assert response.status_code == 200
    assert response.json() == {"status": "mfa_setup_required"}
    assert response.headers["cache-control"] == "no-store"
    (cookie_header,) = response.headers.get_list("set-cookie")
    assert SimpleCookie(cookie_header)["login_challenge"].value != TOKEN
    assert isinstance(replacement, LoginChallenge) and replacement.is_recovery
    assert replacement.recovery_encrypted_secret is None
    assert challenge.consumed_at == NOW and challenge.attempts == 1
    assert replay.status_code == 401 and "set-cookie" not in replay.headers
    assert new_password_challenge.attempts == 1 and new_password_challenge.consumed_at is None
    db.add.assert_called_once()
    update = db.execute.call_args_list[2].args[0].compile()
    assert "used_at IS NULL" in str(update) and "RETURNING recovery_codes.id" in str(update)
    assert set(update.params.values()) == {hash_recovery_code(code), user.id, NOW}


@pytest.mark.parametrize("state", ["expired", "restricted", "attempts-exhausted"])
async def test_recover_rejects_challenges_before_consuming_any_code(
    client: httpx.AsyncClient, db: MagicMock, challenge: LoginChallenge, state: str
) -> None:
    if state == "expired":
        challenge.expires_at = NOW
    elif state == "restricted":
        challenge.is_recovery = True
    else:
        challenge.attempts = 5

    response = await client.post(RECOVER, json={"code": generate_recovery_codes()[0]})

    assert response.status_code == (429 if state == "attempts-exhausted" else 401)
    assert db.execute.call_count == 2
    db.add.assert_not_called()


async def test_recover_rate_limits_before_looking_up_codes(
    client: httpx.AsyncClient, db: MagicMock, user: User
) -> None:
    db.execute.return_value.scalar_one_or_none.side_effect = [user.id, None] * 5
    payload = {"code": generate_recovery_codes()[0]}

    with patch(
        "app.auth.dependencies.reserve_auth_attempt", side_effect=[0, 0, 0, 0, 0, 60]
    ) as reserve:
        responses = [await client.post(RECOVER, json=payload) for _ in range(6)]

    assert all(response.status_code == 401 for response in responses[:5])
    assert responses[5].status_code == 429
    assert responses[5].headers["retry-after"]
    assert db.execute.call_count == 15
    reserve.assert_called_with(db, "recovery", "127.0.0.1", 5, 60)


async def test_recover_does_not_echo_a_malformed_code(
    client: httpx.AsyncClient, db: MagicMock
) -> None:
    code = "private-test-value"

    response = await client.post(RECOVER, json={"code": code})

    assert response.status_code == 422
    assert code not in response.text
    db.execute.assert_not_called()


async def test_only_fresh_enrollment_replaces_credentials_and_grants_access(
    client: httpx.AsyncClient, db: MagicMock, challenge: LoginChallenge, key: bytes
) -> None:
    challenge.is_recovery = True
    cipher = Fernet(key)
    old_encrypted = cipher.encrypt(pyotp.random_base32().encode()).decode()
    factor = MFAFactor(is_enabled=True, encrypted_secret=old_encrypted)
    db.scalar.return_value = factor

    before_setup = await client.post(f"{AUTH}/mfa/verify", json={"code": "000000"})
    setup = await client.post(f"{AUTH}/mfa/setup")
    assert before_setup.status_code == 409 and setup.status_code == 200
    assert factor.encrypted_secret == old_encrypted
    db.add.assert_not_called()
    pending = challenge.recovery_encrypted_secret
    assert pending is not None and pending != old_encrypted
    code = pyotp.TOTP(cipher.decrypt(pending.encode()).decode()).at(NOW)
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    rejected = await client.post(f"{AUTH}/mfa/verify", json={"code": wrong_code})
    assert rejected.status_code == 401 and factor.encrypted_secret == old_encrypted
    db.add.assert_not_called()
    completed = await client.post(f"{AUTH}/mfa/verify", json={"code": code})

    assert completed.status_code == 200
    assert completed.json()["status"] == "authenticated"
    assert completed.headers["cache-control"] == "no-store"
    assert factor.encrypted_secret == pending and factor.verified_at == NOW
    assert factor.last_used_time_step == int(NOW.timestamp()) // 30
    assert challenge.recovery_encrypted_secret is None and challenge.consumed_at == NOW
    updates = [
        call.args[0].table.name
        for call in db.execute.call_args_list if call.args[0].is_update
    ]
    assert updates == ["login_challenges", "user_sessions", "trusted_browsers", "recovery_codes"]
    (new_session,) = db.add.call_args.args
    assert isinstance(new_session, UserSession) and new_session.mfa_verified_at == NOW
    codes = completed.json()["recovery_codes"]
    assert len(set(codes)) == 6
    assert [row.code_hash for row in db.add_all.call_args.args[0]] == [
        hash_recovery_code(code) for code in codes
    ]


@pytest.mark.parametrize("mfa_age", [None, 300, 60])
async def test_regenerate_replaces_codes_only_for_a_recent_mfa_session(
    client: httpx.AsyncClient, db: MagicMock, user: User, mfa_age: int | None
) -> None:
    session = UserSession(
        last_activity_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(hours=1),
        mfa_verified_at=NOW - timedelta(seconds=mfa_age) if mfa_age is not None else None,
    )
    db.execute.return_value.tuples.return_value.one_or_none.return_value = (session, user)
    client.cookies.set("bi3li_session", "s" * 43)

    response = await client.post(REGENERATE)

    if mfa_age != 60:
        assert response.status_code == 403
        db.add_all.assert_not_called()
        assert db.execute.call_count == 2
        return

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    codes = response.json()["recovery_codes"]
    assert len(set(codes)) == 6
    owner_lock, session_lock, cancel_pending, invalidate_codes = (
        call.args[0].compile() for call in db.execute.call_args_list
    )
    assert "FOR UPDATE" in str(owner_lock) and "FOR UPDATE" in str(session_lock)
    assert "UPDATE login_challenges" in str(cancel_pending)
    assert "login_challenges.is_recovery IS true" in str(cancel_pending)
    assert "login_challenges.consumed_at IS NULL" in str(cancel_pending)
    assert set(cancel_pending.params.values()) == {user.id, NOW, None}
    update = db.execute.call_args.args[0].compile()
    assert "UPDATE recovery_codes" in str(update) and "used_at IS NULL" in str(update)
    assert set(invalidate_codes.params.values()) == {user.id, NOW}
    assert [row.code_hash for row in db.add_all.call_args.args[0]] == [
        hash_recovery_code(code) for code in codes
    ]
    db.begin.assert_called_once_with()
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


async def test_recovery_challenge_cannot_authorize_regeneration(
    client: httpx.AsyncClient, db: MagicMock
) -> None:
    response = await client.post(REGENERATE)

    assert response.status_code == 401
    assert "recovery_codes" not in response.json()
    db.execute.assert_not_called()
    db.add_all.assert_not_called()
