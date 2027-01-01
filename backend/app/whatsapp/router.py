import hmac
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.config import WhatsAppWebhookSettings
from app.db.session import get_db
from app.operations.telemetry import record_webhook
from app.whatsapp.gowa_connection_router import router as gowa_connection_router
from app.whatsapp.gowa_router import router as gowa_router
from app.whatsapp.queries import list_whatsapp_accounts
from app.whatsapp.schemas import IncomingBatch, WhatsAppAccountDetails, read_incoming_batches
from app.whatsapp.service import process_incoming_batches, process_status_batches

router = APIRouter(prefix="/api/v1/whatsapp", tags=["whatsapp"])
MAX_BODY_BYTES = 3 * 1024 * 1024
router.include_router(gowa_router)
router.include_router(gowa_connection_router)


@router.get("/accounts")
def accounts(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[WhatsAppAccountDetails]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return [
            WhatsAppAccountDetails.model_validate(account)
            for account in list_whatsapp_accounts(db, user_id=user.id)
        ]
    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="WhatsApp account storage unavailable",
            headers={"Cache-Control": "no-store"},
        ) from None


def get_webhook_settings() -> WhatsAppWebhookSettings:
    try:
        return WhatsAppWebhookSettings()
    except ValidationError:
        raise HTTPException(status_code=503, detail="WhatsApp webhook unavailable") from None


@router.get("/webhook", response_class=PlainTextResponse)
def verify_webhook(request: Request) -> str:
    query = request.query_params
    # Uvicorn's access log uses the ASGI query string when the response starts.
    request.scope["query_string"] = b""
    settings = get_webhook_settings()
    token = query.get("hub.verify_token", "")
    if query.get("hub.mode") != "subscribe" or not hmac.compare_digest(
        token.encode(), settings.verify_token.get_secret_value().encode()
    ):
        raise HTTPException(status_code=403, detail="Webhook verification failed")
    challenge = query.get("hub.challenge")
    if not challenge:
        raise HTTPException(status_code=400, detail="Missing webhook challenge")
    return challenge


async def verified_batches(
    request: Request, settings: Annotated[WhatsAppWebhookSettings, Depends(get_webhook_settings)]
) -> list[tuple[str, IncomingBatch]]:
    signatures = request.headers.getlist("X-Hub-Signature-256")
    if len(signatures) != 1 or not re.fullmatch(r"sha256=[0-9a-f]{64}", signatures[0]):
        record_webhook("rejected")
        raise HTTPException(status_code=403, detail="Invalid webhook signature")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            record_webhook("rejected")
            raise HTTPException(status_code=413, detail="Webhook payload too large")
        body.extend(chunk)

    digest = hmac.digest(settings.app_secret.get_secret_value().encode(), body, "sha256")
    if not hmac.compare_digest(digest.hex(), signatures[0].removeprefix("sha256=")):
        record_webhook("rejected")
        raise HTTPException(status_code=403, detail="Invalid webhook signature")

    try:
        return read_incoming_batches(bytes(body))
    except ValidationError:
        record_webhook("rejected")
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from None


@router.post("/webhook", response_class=Response)
def receive_webhook(
    batches: Annotated[list[tuple[str, IncomingBatch]], Depends(verified_batches)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        process_incoming_batches(db, batches)
        process_status_batches(db, batches)
    except SQLAlchemyError:
        record_webhook("persistence_failed")
        raise HTTPException(status_code=503, detail="Webhook persistence unavailable") from None
    record_webhook("accepted")
    return Response(status_code=200)
