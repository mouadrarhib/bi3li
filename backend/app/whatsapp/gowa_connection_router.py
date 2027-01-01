from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings, get_current_user
from app.auth.models import User, UserSession
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError, RecentMFARequiredError, authorize_recent_mfa
from app.core.admission import limit_expensive
from app.core.config import AuthSettings
from app.db.session import get_db
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWADeviceSettings, GoWASettings
from app.whatsapp.gowa_connection_schemas import (
    ConnectionAction,
    GoWAConnectionAccount,
    GoWAConnectionChange,
    GoWAConnectionResult,
    GoWAConnectionSetup,
    GoWAConnectionSetupResult,
    GoWAConnectionStatus,
)
from app.whatsapp.gowa_connection_service import (
    GoWAConnectionConflict,
    change_connection,
    connection_state,
)
from app.whatsapp.gowa_queries import gowa_connections
from app.whatsapp.gowa_service import find_gowa_binding, new_gowa_binding
from app.whatsapp.service import WhatsAppAssociationError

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
Auth = Annotated[AuthSettings, Depends(get_auth_settings)]
Token = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


def _assignment(settings: GoWASettings, email: str) -> tuple[str, GoWADeviceSettings] | None:
    if not settings.management_enabled:
        return None
    return next(
        (
            (slot, device)
            for slot, device in settings.devices.items()
            if device.pairing_owner == email and device.manage_session
        ),
        None,
    )


@contextmanager
def _management_transaction(
    db: Session, auth: AuthSettings, token: str | None
) -> Iterator[tuple[UserSession, User, datetime]]:
    try:
        with db.begin():
            session, owner, _ = authorize_recent_mfa(
                db, token, auth.session_idle_timeout_seconds, auth.recent_mfa_seconds
            )
            assert session.mfa_verified_at is not None
            yield (
                session,
                owner,
                session.mfa_verified_at + timedelta(seconds=auth.recent_mfa_seconds),
            )
    except InvalidSessionError:
        raise HTTPException(401, "Authentication required", headers=NO_STORE) from None
    except RecentMFARequiredError:
        raise HTTPException(
            403, "Sign in again with your authenticator", headers=NO_STORE
        ) from None
    except (GoWAConnectionConflict, WhatsAppAssociationError, IntegrityError):
        raise HTTPException(
            409, "Connection action no longer available", headers=NO_STORE
        ) from None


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


@router.get("/setup")
def read_setup(response: Response, user: UserDependency, settings: Settings) -> GoWAConnectionSetup:
    response.headers.update(NO_STORE)
    assignment = _assignment(settings, user.email)
    return GoWAConnectionSetup(
        enabled=settings.management_enabled,
        number=assignment[1].pairing_number if assignment else None,
    )


@router.post("/setup", dependencies=[Depends(limit_expensive)])
def start_setup(
    response: Response, settings: Settings, db: Database, auth: Auth, token: Token = None
) -> GoWAConnectionSetupResult:
    response.headers.update(NO_STORE)
    with _management_transaction(db, auth, token) as (session, owner, deadline):
        assignment = _assignment(settings, owner.email)
        if assignment is None:
            raise HTTPException(404, "Not found", headers=NO_STORE)
        slot, device = assignment
        number = device.pairing_number
        assert number is not None
        account = find_gowa_binding(db, user_id=owner.id, slot=slot, number=number)
        if account is None:
            account = new_gowa_binding(user_id=owner.id, slot=slot, number=number, active=False)
            db.add(account)
            db.flush()
        with GoWAClient(settings.base_url, slot, device) as client:
            connection = change_connection(
                db,
                client,
                account,
                owner,
                session,
                "pair",
                confirm=False,
                mfa_deadline=deadline,
            )
        return GoWAConnectionSetupResult(
            account=GoWAConnectionAccount(id=account.id, number=number, manageable=True),
            connection=connection,
        )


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
    auth: Auth,
    token: Token = None,
) -> GoWAConnectionResult:
    response.headers.update(NO_STORE)
    if not settings.management_enabled:
        raise HTTPException(404, "Not found", headers=NO_STORE)
    with _management_transaction(db, auth, token) as (session, owner, deadline):
        account = db.scalar(gowa_connections(owner.id).filter_by(id=account_id).with_for_update())
        if account is None:
            raise HTTPException(404, "Not found", headers=NO_STORE)
        slot = account.phone_number_id.removeprefix("gowa:")
        device = settings.devices.get(slot)
        if device is None or not device.manage_session:
            raise HTTPException(403, "Connection management disabled", headers=NO_STORE)
        with GoWAClient(settings.base_url, slot, device) as client:
            return change_connection(
                db,
                client,
                account,
                owner,
                session,
                action,
                confirm=request.confirm,
                mfa_deadline=deadline,
            )
