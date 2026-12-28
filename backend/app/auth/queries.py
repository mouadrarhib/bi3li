from datetime import datetime, timedelta
from math import ceil
from uuid import UUID

from sqlalchemy import case, delete, extract, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth.models import (
    AuthRateLimit,
    LoginChallenge,
    MFAFactor,
    RecoveryCode,
    TrustedBrowser,
    User,
    UserSession,
)


def insert_user(
    db: Session, *, email: str, hashed_password: str, full_name: str, is_admin: bool
) -> bool:
    statement = (
        insert(User)
        .values(
            email=email,
            hashed_password=hashed_password,
            full_name=full_name,
            is_admin=is_admin,
        )
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    return db.execute(statement).scalar_one_or_none() is not None


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def insert_login_challenge(
    db: Session,
    *,
    user_id: UUID,
    token_hash: str,
    expires_at: datetime,
    is_recovery: bool = False,
) -> None:
    db.add(
        LoginChallenge(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            is_recovery=is_recovery,
        )
    )


def lock_login_challenge(db: Session, token_hash: str) -> tuple[LoginChallenge, User] | None:
    # Lock the user first: recovery can revoke other challenges and sessions.
    owner = db.execute(
        select(User.id)
        .join(LoginChallenge, LoginChallenge.user_id == User.id)
        .where(LoginChallenge.token_hash == token_hash, User.is_active.is_(True))
        .with_for_update(of=User)
    ).scalar_one_or_none()
    if owner is None:
        return None

    statement = (
        select(LoginChallenge, User)
        .join(User, User.id == LoginChallenge.user_id)
        .where(LoginChallenge.token_hash == token_hash, User.is_active.is_(True))
        .with_for_update(of=LoginChallenge)
    )
    return db.execute(statement).tuples().one_or_none()


def get_mfa_factor(db: Session, user_id: UUID) -> MFAFactor | None:
    return db.scalar(select(MFAFactor).where(MFAFactor.user_id == user_id))


def insert_mfa_factor(db: Session, *, user_id: UUID, encrypted_secret: str) -> None:
    db.add(MFAFactor(user_id=user_id, encrypted_secret=encrypted_secret))


def insert_user_session(
    db: Session,
    *,
    user_id: UUID,
    token_hash: str,
    now: datetime,
    expires_at: datetime,
    mfa_verified_at: datetime | None,
) -> None:
    db.add(
        UserSession(
            user_id=user_id,
            token_hash=token_hash,
            created_at=now,
            last_activity_at=now,
            expires_at=expires_at,
            mfa_verified_at=mfa_verified_at,
        )
    )


def lock_user_session(db: Session, token_hash: str) -> tuple[UserSession, User] | None:
    return get_user_session(db, token_hash, for_update=True)


def get_user_session(
    db: Session, token_hash: str, *, for_update: bool = False
) -> tuple[UserSession, User] | None:
    statement = (
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == token_hash)
    )
    if for_update:
        statement = statement.with_for_update(of=UserSession)
    return db.execute(statement).tuples().one_or_none()


def lock_session_owner(db: Session, token_hash: str) -> UUID | None:
    statement = (
        select(User.id)
        .join(UserSession, UserSession.user_id == User.id)
        .where(UserSession.token_hash == token_hash)
        .with_for_update(of=User)
    )
    return db.execute(statement).scalar_one_or_none()


def lock_user_for_trust(db: Session, user_id: UUID) -> User | None:
    statement = (
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return db.scalar(statement)


def lock_trusted_browser(db: Session, user_id: UUID, token_hash: str) -> TrustedBrowser | None:
    statement = (
        select(TrustedBrowser)
        .where(
            TrustedBrowser.user_id == user_id,
            TrustedBrowser.token_hash == token_hash,
            TrustedBrowser.revoked_at.is_(None),
        )
        .with_for_update()
    )
    return db.scalar(statement)


def insert_trusted_browser(db: Session, *, user_id: UUID, token_hash: str, now: datetime) -> None:
    db.add(TrustedBrowser(user_id=user_id, token_hash=token_hash, created_at=now, last_used_at=now))


def revoke_trusted_browsers(
    db: Session, user_id: UUID, now: datetime, *, token_hash: str | None = None
) -> None:
    statement = update(TrustedBrowser).where(
        TrustedBrowser.user_id == user_id, TrustedBrowser.revoked_at.is_(None)
    )
    if token_hash is not None:
        statement = statement.where(TrustedBrowser.token_hash == token_hash)
    db.execute(statement.values(revoked_at=now))


def insert_recovery_codes(db: Session, user_id: UUID, code_hashes: list[str]) -> None:
    db.add_all([RecoveryCode(user_id=user_id, code_hash=digest) for digest in code_hashes])


def consume_recovery_code(db: Session, user_id: UUID, code_hash: str, now: datetime) -> bool:
    statement = (
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user_id,
            RecoveryCode.code_hash == code_hash,
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=now)
        .returning(RecoveryCode.id)
    )
    return db.execute(statement).scalar_one_or_none() is not None


def invalidate_recovery_codes(db: Session, user_id: UUID, now: datetime) -> None:
    db.execute(
        update(RecoveryCode)
        .where(RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None))
        .values(used_at=now)
    )


def invalidate_login_challenges(
    db: Session, user_id: UUID, now: datetime, *, recovery_only: bool = False
) -> None:
    statement = update(LoginChallenge).where(
        LoginChallenge.user_id == user_id, LoginChallenge.consumed_at.is_(None)
    )
    if recovery_only:
        statement = statement.where(LoginChallenge.is_recovery.is_(True))
    db.execute(statement.values(consumed_at=now, recovery_encrypted_secret=None))


def revoke_previous_login_state(db: Session, user_id: UUID, now: datetime) -> None:
    invalidate_login_challenges(db, user_id, now)
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )


def claim_auth_attempt(
    db: Session, scope: str, client_ip: str, limit: int, window_seconds: int
) -> int:
    now = func.statement_timestamp()
    expired = AuthRateLimit.expires_at <= now
    expires_at = now + timedelta(seconds=window_seconds)
    statement = (
        insert(AuthRateLimit)
        .values(scope=scope, client_ip=client_ip, attempts=1, expires_at=expires_at)
        .on_conflict_do_update(
            index_elements=[AuthRateLimit.scope, AuthRateLimit.client_ip],
            set_={
                "attempts": case((expired, 1), else_=AuthRateLimit.attempts + 1),
                "expires_at": case((expired, expires_at), else_=AuthRateLimit.expires_at),
            },
            where=or_(expired, AuthRateLimit.attempts < limit),
        )
        .returning(AuthRateLimit.attempts)
    )
    if db.scalar(statement) is not None:
        return 0

    remaining = db.scalar(
        select(extract("epoch", AuthRateLimit.expires_at - func.statement_timestamp())).where(
            AuthRateLimit.scope == scope, AuthRateLimit.client_ip == client_ip
        )
    )
    return max(1, ceil(remaining or 0))


def prune_auth_rate_limits(db: Session) -> None:
    # Bound cleanup work and never wait for another request's counter lock.
    expired = (
        select(AuthRateLimit.scope, AuthRateLimit.client_ip)
        .where(AuthRateLimit.expires_at <= func.statement_timestamp())
        .order_by(AuthRateLimit.expires_at)
        .limit(32)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        delete(AuthRateLimit).where(
            tuple_(AuthRateLimit.scope, AuthRateLimit.client_ip).in_(expired)
        )
    )
