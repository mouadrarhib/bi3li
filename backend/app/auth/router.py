from collections.abc import AsyncIterator, Awaitable, Callable
from logging import getLogger
from typing import Annotated

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    SESSION_COOKIE,
    enforce_login_rate_limit,
    enforce_mfa_rate_limit,
    enforce_recovery_rate_limit,
    get_auth_settings,
    get_current_user,
    get_mfa_cipher,
    require_csrf_origin,
)
from app.auth.schemas import (
    LoginCredentials,
    LoginResponse,
    LogoutRequest,
    MFASetupResponse,
    MFAVerifyRequest,
    MFAVerifyResponse,
    RecoveryChallengeResponse,
    RecoveryCodeRequest,
    RecoveryCodesResponse,
    UserProfile,
)
from app.auth.service import (
    AuthenticatedLogin,
    InvalidChallengeError,
    InvalidCredentialsError,
    InvalidMFACodeError,
    InvalidRecoveryCodeError,
    InvalidSessionError,
    MFAAlreadyEnabledError,
    MFAAttemptLimitError,
    MFAError,
    MFASetupRequiredError,
    RecentMFARequiredError,
    recover_mfa,
    regenerate_recovery_codes,
    revoke_session,
    revoke_trust_with_recent_mfa,
    setup_mfa,
    start_login,
    verify_mfa,
)
from app.core.config import AuthSettings
from app.db.session import get_db

AUTH_PREFIX = "/api/v1/auth"
CHALLENGE_COOKIE = "login_challenge"
TRUSTED_BROWSER_COOKIE = "bi3li_trusted_browser"
TRUSTED_BROWSER_MAX_AGE = 400 * 24 * 60 * 60
MAX_AUTH_BODY_BYTES = 16 * 1024
logger = getLogger(__name__)
MFA_ERRORS: dict[type[MFAError], tuple[int, str]] = {
    InvalidChallengeError: (401, "Invalid login challenge"),
    InvalidMFACodeError: (401, "Invalid verification code"),
    InvalidRecoveryCodeError: (401, "Invalid recovery code"),
    MFAAlreadyEnabledError: (409, "MFA is already enabled"),
    MFASetupRequiredError: (409, "MFA setup required"),
    MFAAttemptLimitError: (429, "Verification attempt limit reached"),
}


class BoundedAuthRequest(Request):
    async def stream(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in super().stream():
            size += len(chunk)
            if size > MAX_AUTH_BODY_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Authentication request too large",
                    headers={"Cache-Control": "no-store"},
                )
            yield chunk


class AuthRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                if self.body_field is not None:
                    request = BoundedAuthRequest(request.scope, receive=request.receive)
                return await handler(request)
            except SQLAlchemyError as error:
                # Driver errors can contain sensitive SQL parameters and row details.
                logger.error(
                    "Auth database error in %s (%s)", self.name, type(error).__name__
                )
                raise HTTPException(
                    status_code=500,
                    detail="Authentication request failed",
                    headers={"Cache-Control": "no-store"},
                ) from None
            except RequestValidationError:
                # FastAPI's default validation response can echo submitted secrets.
                action = {
                    "login": "login",
                    "mfa_setup": "MFA",
                    "mfa_verify": "MFA",
                    "mfa_recover": "MFA",
                }.get(self.name, "auth")
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid {action} request",
                    headers={"Cache-Control": "no-store"},
                ) from None
            except MFAError as error:
                status, detail = MFA_ERRORS[type(error)]
                raise HTTPException(
                    status_code=status,
                    detail=detail,
                    headers={"Cache-Control": "no-store"},
                ) from None
            except InvalidToken:
                raise HTTPException(
                    status_code=503,
                    detail="MFA unavailable",
                    headers={"Cache-Control": "no-store"},
                ) from None
            except InvalidSessionError:
                raise HTTPException(
                    status_code=401,
                    detail="Authentication required",
                    headers={"Cache-Control": "no-store"},
                ) from None
            except RecentMFARequiredError:
                raise HTTPException(
                    status_code=403,
                    detail="Recent MFA required",
                    headers={"Cache-Control": "no-store"},
                ) from None

        return handle


router = APIRouter(
    prefix=AUTH_PREFIX,
    tags=["auth"],
    route_class=AuthRoute,
    dependencies=[Depends(require_csrf_origin)],
)


def _set_authenticated_cookies(
    response: Response, result: AuthenticatedLogin, settings: AuthSettings
) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(
        CHALLENGE_COOKIE,
        path=AUTH_PREFIX,
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        SESSION_COOKIE,
        value=result.session_token,
        max_age=settings.session_absolute_timeout_seconds,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )
    if result.trusted_browser_token is not None:
        response.set_cookie(
            TRUSTED_BROWSER_COOKIE,
            value=result.trusted_browser_token,
            max_age=TRUSTED_BROWSER_MAX_AGE,
            path=AUTH_PREFIX,
            secure=settings.secure_cookies,
            httponly=True,
            samesite="lax",
        )


def _clear_trusted_browser_cookie(response: Response, settings: AuthSettings) -> None:
    response.delete_cookie(
        TRUSTED_BROWSER_COOKIE,
        path=AUTH_PREFIX,
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


def _set_challenge_cookie(response: Response, token: str, settings: AuthSettings) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        key=CHALLENGE_COOKIE,
        value=token,
        max_age=settings.challenge_ttl_seconds,
        path=AUTH_PREFIX,
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )


@router.post("/login", dependencies=[Depends(enforce_login_rate_limit)])
def login(
    credentials: LoginCredentials,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    trusted_browser: Annotated[str | None, Cookie(alias=TRUSTED_BROWSER_COOKIE)] = None,
) -> LoginResponse:
    try:
        result = start_login(
            db,
            credentials,
            settings.challenge_ttl_seconds,
            settings.session_absolute_timeout_seconds,
            trusted_browser,
        )
    except InvalidCredentialsError:
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"Cache-Control": "no-store"},
        ) from None

    if isinstance(result, AuthenticatedLogin):
        _set_authenticated_cookies(response, result, settings)
        return LoginResponse(status="authenticated")

    _set_challenge_cookie(response, result.challenge_token, settings)
    return LoginResponse(status=result.status)


@router.post("/mfa/setup", dependencies=[Depends(enforce_mfa_rate_limit)])
def mfa_setup(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    cipher: Annotated[Fernet, Depends(get_mfa_cipher)],
    challenge: Annotated[str | None, Cookie(alias=CHALLENGE_COOKIE)] = None,
) -> MFASetupResponse:
    qr_code = setup_mfa(db, challenge, cipher)
    response.headers["Cache-Control"] = "no-store"
    return MFASetupResponse(qr_code_base64=qr_code)


@router.post(
    "/mfa/verify", response_model_exclude_none=True, dependencies=[Depends(enforce_mfa_rate_limit)]
)
def mfa_verify(
    payload: MFAVerifyRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    cipher: Annotated[Fernet, Depends(get_mfa_cipher)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    challenge: Annotated[str | None, Cookie(alias=CHALLENGE_COOKIE)] = None,
    trusted_browser: Annotated[str | None, Cookie(alias=TRUSTED_BROWSER_COOKIE)] = None,
) -> MFAVerifyResponse:
    result = verify_mfa(
        db,
        challenge,
        payload.code.get_secret_value(),
        cipher,
        settings.session_absolute_timeout_seconds,
        remember_browser=payload.remember_browser,
        trusted_browser_token=trusted_browser,
    )
    _set_authenticated_cookies(response, result, settings)
    return MFAVerifyResponse(recovery_codes=result.recovery_codes)


@router.post("/mfa/recover", dependencies=[Depends(enforce_recovery_rate_limit)])
def mfa_recover(
    payload: RecoveryCodeRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    challenge: Annotated[str | None, Cookie(alias=CHALLENGE_COOKIE)] = None,
) -> RecoveryChallengeResponse:
    token = recover_mfa(
        db, challenge, payload.code.get_secret_value(), settings.challenge_ttl_seconds
    )
    _set_challenge_cookie(response, token, settings)
    return RecoveryChallengeResponse()


@router.post("/mfa/recovery-codes/regenerate")
def regenerate_mfa_recovery_codes(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> RecoveryCodesResponse:
    codes = regenerate_recovery_codes(
        db, token, settings.session_idle_timeout_seconds, settings.recent_mfa_seconds
    )
    response.headers["Cache-Control"] = "no-store"
    return RecoveryCodesResponse(recovery_codes=codes)


@router.get("/me")
def me(
    response: Response, user: Annotated[UserProfile, Depends(get_current_user)]
) -> UserProfile:
    response.headers["Cache-Control"] = "no-store"
    return user


@router.post("/logout", status_code=204)
def logout(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    payload: LogoutRequest | None = None,
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    trusted_browser: Annotated[str | None, Cookie(alias=TRUSTED_BROWSER_COOKIE)] = None,
) -> None:
    forget_browser = payload.forget_browser if payload is not None else False
    revoke_session(
        db, token, settings.session_idle_timeout_seconds,
        forget_browser=forget_browser, trusted_browser_token=trusted_browser,
    )
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )
    if forget_browser:
        _clear_trusted_browser_cookie(response, settings)


@router.post("/trusted-browsers/revoke-all", status_code=204)
def revoke_all_browsers(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> None:
    revoke_trust_with_recent_mfa(
        db, token, settings.session_idle_timeout_seconds, settings.recent_mfa_seconds
    )
    response.headers["Cache-Control"] = "no-store"
    _clear_trusted_browser_cookie(response, settings)
