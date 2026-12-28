from functools import lru_cache
from ipaddress import ip_address
from typing import Annotated

from cryptography.fernet import Fernet
from fastapi import Cookie, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError, authenticate_session, reserve_auth_attempt
from app.core.config import AuthSettings
from app.db.session import get_db

SESSION_COOKIE = "bi3li_session"


@lru_cache
def get_auth_settings() -> AuthSettings:
    return AuthSettings()


def has_trusted_origin(connection: HTTPConnection, settings: AuthSettings) -> bool:
    origins = connection.headers.getlist("origin")
    return (
        len(origins) == 1 and origins[0] != "null" and origins[0] in settings.allowed_csrf_origins
    )


def require_csrf_origin(
    request: Request, settings: Annotated[AuthSettings, Depends(get_auth_settings)]
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return

    if not has_trusted_origin(request, settings):
        raise HTTPException(
            status_code=403,
            detail="Untrusted request origin",
            headers={"Cache-Control": "no-store"},
        )


def get_current_user(
    _csrf: Annotated[None, Depends(require_csrf_origin)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> UserProfile:
    try:
        return authenticate_session(db, token, settings.session_idle_timeout_seconds)
    except InvalidSessionError:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"Cache-Control": "no-store"},
        ) from None


def get_mfa_cipher(
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> Fernet:
    try:
        if settings.mfa_encryption_key is not None:
            return Fernet(settings.mfa_encryption_key.get_secret_value())
    except ValueError:
        pass

    raise HTTPException(
        status_code=503,
        detail="MFA unavailable",
        headers={"Cache-Control": "no-store"},
    )


def _enforce_rate_limit(
    request: Request, db: Session, settings: AuthSettings, scope: str, detail: str
) -> None:
    host = request.client.host if request.client else ""
    try:
        client = str(ip_address(host.split("%", 1)[0]))
    except ValueError:
        client = "unknown"
    retry_after = reserve_auth_attempt(
        db,
        scope,
        client,
        settings.login_rate_limit_attempts,
        settings.login_rate_limit_window_seconds,
    )
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )


def enforce_login_rate_limit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    _enforce_rate_limit(request, db, settings, "login", "Too many login attempts")


def enforce_recovery_rate_limit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    _enforce_rate_limit(request, db, settings, "recovery", "Too many recovery attempts")
