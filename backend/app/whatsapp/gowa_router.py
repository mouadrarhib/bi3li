import hmac
import re
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.db.session import get_db
from app.operations.telemetry import record_webhook
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWASettings, SlotID
from app.whatsapp.gowa_schemas import (
    GoWAChatReconcileRequest,
    GoWAConnectionDetails,
    GoWAEvent,
    GoWAReconcileRequest,
    GoWAReconcileResult,
    valid_event_time,
)
from app.whatsapp.gowa_service import GoWABindingError, GoWAReplayConflict, receive_event, reconcile
from app.whatsapp.queries import get_whatsapp_account

router = APIRouter(prefix="/gowa", tags=["whatsapp"])
MAX_GOWA_BODY = 512 * 1024
NO_STORE = {"Cache-Control": "no-store"}


def get_gowa_settings() -> GoWASettings:
    try:
        settings = GoWASettings()
    except (ValidationError, SettingsError):
        raise HTTPException(503, "GoWA configuration unavailable", headers=NO_STORE) from None
    if not settings.enabled:
        raise HTTPException(404, "Not found", headers=NO_STORE)
    return settings


def _one(request: Request, header: str) -> str:
    values = request.headers.getlist(header)
    return values[0] if len(values) == 1 else ""


async def verified_gowa_event(
    slot: SlotID,
    request: Request,
    settings: Annotated[GoWASettings, Depends(get_gowa_settings)],
) -> tuple[GoWAEvent, UUID, str]:
    device = settings.devices.get(slot)
    if device is None:
        raise HTTPException(404, "Not found")
    signed_at = _one(request, "X-Webhook-Timestamp")
    signature = _one(request, "X-Webhook-Signature-256")
    original = _one(request, "X-Hub-Signature-256")
    delivery = _one(request, "X-Webhook-Request-Id")
    now = datetime.now(UTC)
    if (
        not re.fullmatch(r"[0-9]{1,12}", signed_at)
        or abs(now.timestamp() - int(signed_at)) > 120
        or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature)
        or not re.fullmatch(r"sha256=[0-9a-f]{64}", original)
        or not re.fullmatch(r"[a-fA-F0-9-]{36}", delivery)
    ):
        record_webhook("rejected")
        raise HTTPException(403, "Invalid webhook authentication")
    try:
        delivery_id = UUID(delivery)
    except ValueError:
        raise HTTPException(403, "Invalid webhook authentication") from None
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_GOWA_BODY:
            record_webhook("rejected")
            raise HTTPException(413, "Webhook payload too large")
        body.extend(chunk)
    key = device.webhook_secret.get_secret_value().encode()
    if not (
        hmac.compare_digest(hmac.digest(key, body, "sha256").hex(), original[7:])
        and hmac.compare_digest(
            hmac.digest(key, signed_at.encode() + b"." + body, "sha256").hex(), signature[7:]
        )
    ):
        record_webhook("rejected")
        raise HTTPException(403, "Invalid webhook authentication")
    try:
        event = GoWAEvent.model_validate_json(body)
    except ValidationError:
        raise HTTPException(400, "Invalid webhook payload") from None
    if event.device_id != slot or not valid_event_time(event.timestamp, now):
        raise HTTPException(403, "Invalid provider binding")
    return event, delivery_id, sha256(body).hexdigest()


@router.post("/webhook/{slot}", status_code=204, response_class=Response)
def webhook(
    slot: SlotID,
    verified: Annotated[tuple[GoWAEvent, UUID, str], Depends(verified_gowa_event)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        receive_event(db, slot, *verified)
    except (GoWABindingError, GoWAReplayConflict):
        record_webhook("rejected")
        raise HTTPException(403, "Invalid provider binding or conflicting replay") from None
    except SQLAlchemyError:
        record_webhook("persistence_failed")
        raise HTTPException(503, "Webhook persistence unavailable") from None
    record_webhook("accepted")
    return Response(status_code=204)


@router.get("/accounts/{account_id}/status", dependencies=[Depends(limit_expensive)])
def connection_status(
    account_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    settings: Annotated[GoWASettings, Depends(get_gowa_settings)],
    db: Annotated[Session, Depends(get_db)],
) -> GoWAConnectionDetails:
    response.headers.update(NO_STORE)
    try:
        with db.begin():
            account = get_whatsapp_account(db, user_id=user.id, account_id=account_id)
            if account is None or account.provider != "gowa" or not account.is_active:
                raise HTTPException(404, "Not found", headers=NO_STORE)
            slot = account.phone_number_id.removeprefix("gowa:")
            jid = account.gowa_jid
        device = settings.devices.get(slot)
        if device is None:
            return GoWAConnectionDetails(ready=False)
        with GoWAClient(settings.base_url, slot, device, jid=jid) as client:
            client.connected_status()
    except (GoWAConnectionError, WhatsAppAPIError, SQLAlchemyError):
        return GoWAConnectionDetails(ready=False)
    return GoWAConnectionDetails(ready=True)


@router.post("/conversations/{conversation_id}/reconcile", dependencies=[Depends(limit_expensive)])
def reconcile_history(
    conversation_id: UUID,
    request: GoWAReconcileRequest,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    settings: Annotated[GoWASettings, Depends(get_gowa_settings)],
    db: Annotated[Session, Depends(get_db)],
) -> GoWAReconcileResult:
    response.headers.update(NO_STORE)
    return _reconcile_or_error(
        db,
        settings,
        user_id=user.id,
        conversation_id=conversation_id,
        since=request.since,
    )


@router.post("/accounts/{account_id}/reconcile", dependencies=[Depends(limit_expensive)])
def reconcile_new_chat(
    account_id: UUID,
    request: GoWAChatReconcileRequest,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    settings: Annotated[GoWASettings, Depends(get_gowa_settings)],
    db: Annotated[Session, Depends(get_db)],
) -> GoWAReconcileResult:
    response.headers.update(NO_STORE)
    return _reconcile_or_error(
        db,
        settings,
        user_id=user.id,
        account_id=account_id,
        peer=request.chat,
        since=request.since,
    )


def _reconcile_or_error(
    db: Session,
    settings: GoWASettings,
    *,
    user_id: UUID,
    since: datetime,
    conversation_id: UUID | None = None,
    account_id: UUID | None = None,
    peer: str | None = None,
) -> GoWAReconcileResult:
    try:
        return reconcile(
            db,
            settings,
            user_id=user_id,
            since=since,
            conversation_id=conversation_id,
            account_id=account_id,
            peer=peer,
        )
    except GoWABindingError:
        raise HTTPException(404, "Not found", headers=NO_STORE) from None
    except ValueError:
        raise HTTPException(422, "Invalid reconciliation window", headers=NO_STORE) from None
    except (GoWAConnectionError, WhatsAppAPIError, SQLAlchemyError):
        raise HTTPException(503, "GoWA reconciliation unavailable", headers=NO_STORE) from None
