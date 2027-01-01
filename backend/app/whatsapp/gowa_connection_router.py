from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.orm import Session

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings, get_current_user
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError, RecentMFARequiredError, authorize_recent_mfa
from app.core.admission import limit_expensive
from app.core.config import AuthSettings
from app.db.session import get_db
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.gowa_connection_schemas import (
    ConnectionAction,
    GoWAConnectionAccount,
    GoWAConnectionChange,
    GoWAConnectionResult,
    GoWAConnectionStatus,
)
from app.whatsapp.gowa_connection_service import (
    GoWAConnectionConflict,
    change_connection,
    connection_state,
)
from app.whatsapp.gowa_queries import gowa_connections

router = APIRouter(prefix="/gowa/connections", tags=["whatsapp"])
NO_STORE = {"Cache-Control": "no-store"}


def management_settings() -> GoWASettings:
    try:
        return GoWASettings()
    except (ValidationError, SettingsError):
        raise HTTPException(503, "GoWA configuration unavailable", headers=NO_STORE) from None


UserDependency = Annotated[UserProfile, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]
Settings = Annotated[GoWASettings, Depends(management_settings)]


@router.get("")
def list_connections(
    response: Response, user: UserDependency, settings: Settings, db: Database
) -> list[GoWAConnectionAccount]:
    response.headers.update(NO_STORE)
    if not (settings.enabled or settings.management_enabled):
        return []
    managed_ids = {
        f"gowa:{slot}"
        for slot, device in settings.devices.items()
        if settings.management_enabled and device.manage_session
    }
    with db.begin():
        accounts = db.scalars(gowa_connections(user.id).order_by("created_at"))
        return [
            GoWAConnectionAccount(
                id=account.id,
                number=account.phone_number,
                manageable=account.phone_number_id in managed_ids,
            )
            for account in accounts
        ]


@router.get("/{account_id}", dependencies=[Depends(limit_expensive)])
def read_connection(
    account_id: UUID, response: Response, user: UserDependency, settings: Settings, db: Database
) -> GoWAConnectionStatus:
    response.headers.update(NO_STORE)
    if not (settings.enabled or settings.management_enabled):
        raise HTTPException(404, "Not found", headers=NO_STORE)
    with db.begin():
        account = db.scalar(gowa_connections(user.id).filter_by(id=account_id))
        if account is None:
            raise HTTPException(404, "Not found", headers=NO_STORE)
        slot = account.phone_number_id.removeprefix("gowa:")
        device = settings.devices.get(slot)
        # Detach the snapshot so the network read doesn't hold a DB transaction.
        db.expunge(account)
    if device is not None:
        try:
            with GoWAClient(settings.base_url, slot, device) as client:
                return connection_state(account, client.status())
        except (GoWAConnectionError, WhatsAppAPIError):
            pass
    return GoWAConnectionStatus(state="unavailable")


@router.post("/{account_id}/{action}", dependencies=[Depends(limit_expensive)])
def update_connection(
    account_id: UUID,
    action: ConnectionAction,
    request: GoWAConnectionChange,
    response: Response,
    settings: Settings,
    db: Database,
    auth: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> GoWAConnectionResult:
    response.headers.update(NO_STORE)
    if not settings.management_enabled:
        raise HTTPException(404, "Not found", headers=NO_STORE)
    try:
        with db.begin():
            session, owner, _ = authorize_recent_mfa(
                db, token, auth.session_idle_timeout_seconds, auth.recent_mfa_seconds
            )
            account = db.scalar(
                gowa_connections(owner.id).filter_by(id=account_id).with_for_update()
            )
            if account is None:
                raise HTTPException(404, "Not found", headers=NO_STORE)
            slot = account.phone_number_id.removeprefix("gowa:")
            device = settings.devices.get(slot)
            if device is None or not device.manage_session:
                raise HTTPException(403, "Connection management disabled", headers=NO_STORE)
            assert session.mfa_verified_at is not None
            with GoWAClient(settings.base_url, slot, device) as client:
                return change_connection(
                    db,
                    client,
                    account,
                    owner,
                    session,
                    action,
                    confirm=request.confirm,
                    mfa_deadline=session.mfa_verified_at
                    + timedelta(seconds=auth.recent_mfa_seconds),
                )
    except InvalidSessionError:
        raise HTTPException(401, "Authentication required", headers=NO_STORE) from None
    except RecentMFARequiredError:
        raise HTTPException(
            403, "Sign in again with your authenticator", headers=NO_STORE
        ) from None
    except GoWAConnectionConflict:
        raise HTTPException(
            409, "Connection action no longer available", headers=NO_STORE
        ) from None
