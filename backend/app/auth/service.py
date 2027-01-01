from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.auth.models import LoginChallenge, User, UserSession
from app.auth.queries import (
    claim_auth_attempt,
    consume_recovery_code,
    get_mfa_factor,
    get_user_by_email,
    get_user_session,
    insert_login_challenge,
    insert_mfa_factor,
    insert_recovery_codes,
    insert_trusted_browser,
    insert_user,
    insert_user_session,
    invalidate_login_challenges,
    invalidate_recovery_codes,
    lock_login_challenge,
    lock_session_owner,
    lock_trusted_browser,
    lock_user_for_trust,
    lock_user_session,
    prune_auth_rate_limits,
    revoke_previous_login_state,
    revoke_trusted_browsers,
)
from app.auth.schemas import AdminCredentials, LoginCredentials, LoginStatus, UserProfile
from app.auth.security import (
    DUMMY_PASSWORD_HASH,
    create_totp_qr_code,
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_challenge_token,
    generate_recovery_codes,
    generate_session_token,
    generate_totp_secret,
    generate_trusted_browser_token,
    hash_challenge_token,
    hash_password,
    hash_recovery_code,
    hash_session_token,
    hash_trusted_browser_token,
    is_auth_token,
    verify_password,
    verify_totp_time_step,
)

MAX_MFA_ATTEMPTS = 5


class DuplicateEmailError(Exception):
    """An account with the normalized email already exists."""


class InvalidCredentialsError(Exception):
    """The submitted credentials do not identify an active account."""


class InvalidSessionError(Exception):
    """The session is missing, invalid, or no longer active."""


class RecentMFARequiredError(Exception):
    """The current session has no recent MFA verification."""


@dataclass(frozen=True)
class AuthenticatedLogin:
    session_token: str = field(repr=False)
    trusted_browser_token: str | None = field(default=None, repr=False)
    recovery_codes: list[str] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PendingLogin:
    challenge_token: str = field(repr=False)
    status: LoginStatus


class MFAError(Exception):
    """An expected rejection during MFA setup or verification."""


class InvalidChallengeError(MFAError):
    pass


class MFAAttemptLimitError(MFAError):
    pass


class MFAAlreadyEnabledError(MFAError):
    pass


class MFASetupRequiredError(MFAError):
    pass


class InvalidMFACodeError(MFAError):
    pass


class InvalidRecoveryCodeError(MFAError):
    pass


def create_admin(db: Session, credentials: AdminCredentials, *, is_admin: bool = True) -> None:
    hashed_password = hash_password(credentials.password.get_secret_value())
    with db.begin():
        if not insert_user(
            db,
            email=credentials.email,
            hashed_password=hashed_password,
            full_name=credentials.full_name,
            is_admin=is_admin,
        ):
            raise DuplicateEmailError


def reserve_auth_attempt(
    db: Session, scope: str, client_ip: str, limit: int, window_seconds: int
) -> int:
    with db.begin():
        retry_after = claim_auth_attempt(db, scope, client_ip, limit, window_seconds)
        if not retry_after:
            prune_auth_rate_limits(db)
    return retry_after


def start_login(
    db: Session,
    credentials: LoginCredentials,
    challenge_ttl_seconds: int,
    session_absolute_timeout_seconds: int,
    trusted_browser_token: str | None,
) -> PendingLogin | AuthenticatedLogin:
    with db.begin():
        user = get_user_by_email(db, credentials.email)
        password_hash = user.hashed_password if user else DUMMY_PASSWORD_HASH
        password_valid = verify_password(credentials.password.get_secret_value(), password_hash)
        if not password_valid or user is None or not user.is_active:
            raise InvalidCredentialsError

        if is_auth_token(trusted_browser_token):
            locked_user = lock_user_for_trust(db, user.id)
            if (
                locked_user is None
                or not locked_user.is_active
                or locked_user.hashed_password != password_hash
            ):
                raise InvalidCredentialsError

        now = datetime.now(UTC)
        factor = get_mfa_factor(db, user.id)
        mfa_enabled = factor is not None and factor.is_enabled
        if mfa_enabled:
            rotated_token = _rotate_trusted_browser(db, user.id, trusted_browser_token, now)
            if rotated_token is not None:
                session_token = _create_session(
                    db, user.id, now, session_absolute_timeout_seconds, mfa_verified_at=None
                )
                return AuthenticatedLogin(session_token, rotated_token)

        token = generate_challenge_token()
        insert_login_challenge(
            db,
            user_id=user.id,
            token_hash=hash_challenge_token(token),
            expires_at=now + timedelta(seconds=challenge_ttl_seconds),
        )

    return PendingLogin(token, "mfa_required" if mfa_enabled else "mfa_setup_required")


def _rotate_trusted_browser(
    db: Session, user_id: UUID, token: str | None, now: datetime
) -> str | None:
    if not is_auth_token(token):
        return None
    browser = lock_trusted_browser(db, user_id, hash_trusted_browser_token(token))
    if browser is None:
        return None

    new_token = generate_trusted_browser_token()
    browser.token_hash = hash_trusted_browser_token(new_token)
    browser.last_used_at = now
    return new_token


def _remember_trusted_browser(db: Session, user_id: UUID, token: str | None, now: datetime) -> str:
    rotated_token = _rotate_trusted_browser(db, user_id, token, now)
    if rotated_token is not None:
        return rotated_token

    new_token = generate_trusted_browser_token()
    insert_trusted_browser(
        db, user_id=user_id, token_hash=hash_trusted_browser_token(new_token), now=now
    )
    return new_token


def _create_session(
    db: Session,
    user_id: UUID,
    now: datetime,
    absolute_timeout_seconds: int,
    *,
    mfa_verified_at: datetime | None,
) -> str:
    token = generate_session_token()
    insert_user_session(
        db,
        user_id=user_id,
        token_hash=hash_session_token(token),
        now=now,
        expires_at=now + timedelta(seconds=absolute_timeout_seconds),
        mfa_verified_at=mfa_verified_at,
    )
    return token


def _require_login_challenge(
    db: Session, token: str | None
) -> tuple[LoginChallenge, User, datetime]:
    if not is_auth_token(token):
        raise InvalidChallengeError

    record = lock_login_challenge(db, hash_challenge_token(token))
    if record is None:
        raise InvalidChallengeError

    challenge, user = record
    now = datetime.now(UTC)
    if challenge.consumed_at is not None or challenge.expires_at <= now:
        raise InvalidChallengeError
    if challenge.attempts >= MAX_MFA_ATTEMPTS:
        raise MFAAttemptLimitError
    return challenge, user, now


def setup_mfa(db: Session, token: str | None, cipher: Fernet) -> str:
    with db.begin():
        challenge, user, _ = _require_login_challenge(db, token)
        if challenge.is_recovery:
            if challenge.recovery_encrypted_secret is None:
                secret = generate_totp_secret()
                challenge.recovery_encrypted_secret = encrypt_totp_secret(secret, cipher)
            else:
                secret = decrypt_totp_secret(challenge.recovery_encrypted_secret, cipher)
        else:
            factor = get_mfa_factor(db, user.id)
            if factor is None:
                secret = generate_totp_secret()
                insert_mfa_factor(
                    db, user_id=user.id, encrypted_secret=encrypt_totp_secret(secret, cipher)
                )
            else:
                if factor.is_enabled:
                    raise MFAAlreadyEnabledError
                secret = decrypt_totp_secret(factor.encrypted_secret, cipher)

        qr_code = create_totp_qr_code(secret, user.email)

    return qr_code


def recover_mfa(db: Session, token: str | None, code: str, challenge_ttl_seconds: int) -> str:
    restricted_token = None
    with db.begin():
        challenge, user, now = _require_login_challenge(db, token)
        if challenge.is_recovery:
            raise InvalidChallengeError

        factor = get_mfa_factor(db, user.id)
        challenge.attempts += 1
        if (
            factor is not None
            and factor.is_enabled
            and consume_recovery_code(db, user.id, hash_recovery_code(code), now)
        ):
            challenge.consumed_at = now
            restricted_token = generate_challenge_token()
            insert_login_challenge(
                db,
                user_id=user.id,
                token_hash=hash_challenge_token(restricted_token),
                expires_at=now + timedelta(seconds=challenge_ttl_seconds),
                is_recovery=True,
            )

    if restricted_token is None:
        raise InvalidRecoveryCodeError
    return restricted_token


def _replace_recovery_codes(db: Session, user_id: UUID, now: datetime) -> list[str]:
    codes = generate_recovery_codes()
    invalidate_recovery_codes(db, user_id, now)
    insert_recovery_codes(db, user_id, [hash_recovery_code(code) for code in codes])
    return codes


def verify_mfa(
    db: Session,
    token: str | None,
    code: str,
    cipher: Fernet,
    session_absolute_timeout_seconds: int,
    *,
    remember_browser: bool,
    trusted_browser_token: str | None,
) -> AuthenticatedLogin:
    result = None
    with db.begin():
        challenge, user, now = _require_login_challenge(db, token)
        factor = get_mfa_factor(db, user.id)
        if factor is None:
            raise MFASetupRequiredError

        encrypted_secret = (
            challenge.recovery_encrypted_secret
            if challenge.is_recovery
            else factor.encrypted_secret
        )
        if encrypted_secret is None:
            raise MFASetupRequiredError

        secret = decrypt_totp_secret(encrypted_secret, cipher)
        step = verify_totp_time_step(secret, code, now)
        challenge.attempts += 1
        previous_step = None if challenge.is_recovery else factor.last_used_time_step
        if step is not None and (previous_step is None or step > previous_step):
            factor.last_used_time_step = step
            challenge.consumed_at = now
            recovery_codes = None
            if challenge.is_recovery:
                factor.encrypted_secret = encrypted_secret
                challenge.recovery_encrypted_secret = None
                revoke_previous_login_state(db, user.id, now)
                revoke_trusted_browsers(db, user.id, now)
            if challenge.is_recovery or not factor.is_enabled:
                factor.is_enabled = True
                factor.verified_at = now
                recovery_codes = _replace_recovery_codes(db, user.id, now)
            session_token = _create_session(
                db,
                user.id,
                now,
                session_absolute_timeout_seconds,
                mfa_verified_at=now,
            )
            browser_token = (
                _remember_trusted_browser(
                    db, user.id, None if challenge.is_recovery else trusted_browser_token, now
                )
                if remember_browser
                else None
            )
            result = AuthenticatedLogin(session_token, browser_token, recovery_codes)

    # Fail after commit so wrong or replayed codes still use an attempt.
    if result is None:
        raise InvalidMFACodeError
    return result


def _require_user_session(
    db: Session,
    token: str | None,
    idle_timeout_seconds: int,
    *,
    lock_owner: bool = False,
    read_only: bool = False,
) -> tuple[UserSession, User, datetime]:
    if not is_auth_token(token):
        raise InvalidSessionError

    token_hash = hash_session_token(token)
    if lock_owner and lock_session_owner(db, token_hash) is None:
        raise InvalidSessionError

    record = get_user_session(db, token_hash) if read_only else lock_user_session(db, token_hash)
    if record is None:
        raise InvalidSessionError

    session, user = record
    now = datetime.now(UTC)
    if (
        not user.is_active
        or session.revoked_at is not None
        or _session_deadline(session, idle_timeout_seconds) <= now
    ):
        raise InvalidSessionError
    return session, user, now


def _session_deadline(session: UserSession, idle_timeout_seconds: int) -> datetime:
    idle_deadline = session.last_activity_at + timedelta(seconds=idle_timeout_seconds)
    return min(session.expires_at, idle_deadline)


def check_session(db: Session, token: str, idle_timeout_seconds: int) -> tuple[UUID, datetime]:
    """Validate a session without prolonging it for a passive connection."""
    with db.begin():
        session, user, _ = _require_user_session(db, token, idle_timeout_seconds, read_only=True)
        return user.id, _session_deadline(session, idle_timeout_seconds)


def authenticate_session(db: Session, token: str | None, idle_timeout_seconds: int) -> UserProfile:
    with db.begin():
        session, user, now = _require_user_session(db, token, idle_timeout_seconds)
        session.last_activity_at = now
        return UserProfile.model_validate(user)


def authorize_device_session(
    db: Session, token: str | None, idle_timeout_seconds: int, *, write: bool
) -> UserSession:
    # Background push lookups must not extend the inactivity deadline.
    session, _, _ = _require_user_session(db, token, idle_timeout_seconds, read_only=not write)
    return session


def authorize_recent_mfa(
    db: Session, token: str | None, idle_timeout_seconds: int, recent_mfa_seconds: int
) -> tuple[UserSession, User, datetime]:
    """Authorize a sensitive operation inside the caller's transaction."""
    return _require_recent_mfa_session(db, token, idle_timeout_seconds, recent_mfa_seconds)


def authorize_operator(
    db: Session, token: str | None, idle_timeout_seconds: int, *, recent_mfa_seconds: int | None
) -> UUID | None:
    if recent_mfa_seconds is None:
        _, user, _ = _require_user_session(db, token, idle_timeout_seconds, read_only=True)
    else:
        _, user, _ = _require_recent_mfa_session(db, token, idle_timeout_seconds, recent_mfa_seconds)
    return user.id if user.is_admin else None


def revoke_session(
    db: Session,
    token: str | None,
    idle_timeout_seconds: int,
    *,
    forget_browser: bool,
    trusted_browser_token: str | None,
) -> None:
    with db.begin():
        session, _, now = _require_user_session(db, token, idle_timeout_seconds)
        session.last_activity_at = now
        session.revoked_at = now
        if forget_browser and is_auth_token(trusted_browser_token):
            revoke_trusted_browsers(
                db,
                session.user_id,
                now,
                token_hash=hash_trusted_browser_token(trusted_browser_token),
            )


def revoke_all_trusted_browsers(db: Session, user_id: UUID, now: datetime) -> None:
    """Revoke all trust in the caller's transaction, serialized with trust issuance."""
    lock_user_for_trust(db, user_id)
    revoke_trusted_browsers(db, user_id, now)


def revoke_trust_with_recent_mfa(
    db: Session,
    token: str | None,
    idle_timeout_seconds: int,
    recent_mfa_seconds: int,
) -> None:
    with db.begin():
        session, user, now = _require_recent_mfa_session(
            db, token, idle_timeout_seconds, recent_mfa_seconds
        )
        revoke_all_trusted_browsers(db, user.id, now)
        session.last_activity_at = now


def _require_recent_mfa_session(
    db: Session, token: str | None, idle_timeout_seconds: int, recent_mfa_seconds: int
) -> tuple[UserSession, User, datetime]:
    session, user, now = _require_user_session(db, token, idle_timeout_seconds, lock_owner=True)
    verified_at = session.mfa_verified_at
    if verified_at is None or not timedelta(0) <= now - verified_at < timedelta(
        seconds=recent_mfa_seconds
    ):
        raise RecentMFARequiredError
    return session, user, now


def regenerate_recovery_codes(
    db: Session, token: str | None, idle_timeout_seconds: int, recent_mfa_seconds: int
) -> list[str]:
    with db.begin():
        session, user, now = _require_recent_mfa_session(
            db, token, idle_timeout_seconds, recent_mfa_seconds
        )
        invalidate_login_challenges(db, user.id, now, recovery_only=True)
        codes = _replace_recovery_codes(db, user.id, now)
        session.last_activity_at = now
    return codes
