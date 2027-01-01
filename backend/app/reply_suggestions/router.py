from logging import getLogger
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import AI_UNAVAILABLE
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.core.config import ReplyGuidanceSettings, WhatsAppSettings
from app.customer_intelligence.provider import AIUnavailable, DeepSeekExtractor, ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_db, get_session_factory
from app.reply_suggestions import automatic_queries, batch_queries, queries
from app.reply_suggestions.guidance import GuidanceUnavailable, load_guidance
from app.reply_suggestions.schemas import (
    AutomaticSendingStatus,
    PreparationSettings,
    PreparedReply,
    SuggestedReply,
)
from app.reply_suggestions.service import suggest_reply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.automatic_target import gowa_automatic_target
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage
from app.whatsapp.queries import list_whatsapp_accounts

router = APIRouter(prefix="/api/v1/conversations", tags=["reply suggestions"])
settings_router = APIRouter(prefix="/api/v1/account", tags=["reply suggestions"])
NO_STORE = {"Cache-Control": "no-store"}
logger = getLogger("uvicorn.error.bi3li.automatic_sending")


@settings_router.get("/reply-preparation")
def get_preparation_settings(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PreparationSettings:
    response.headers.update(NO_STORE)
    return PreparationSettings(enabled=queries.preparation_enabled(db, user.id))


@settings_router.patch("/reply-preparation")
def update_preparation_settings(
    settings: PreparationSettings,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PreparationSettings:
    response.headers.update(NO_STORE)
    with db.begin():
        queries.set_preparation_enabled(db, user.id, settings.enabled)
    return settings


def automatic_transport_settings() -> WhatsAppSettings | None:
    try:
        return WhatsAppSettings()
    except ValidationError:
        return None


@settings_router.get("/automatic-sending")
def get_automatic_sending(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(automatic_transport_settings)],
    account_id: Annotated[UUID | None, Query()] = None,
    meta: bool = False,
) -> AutomaticSendingStatus:
    response.headers.update(NO_STORE)
    target = (
        automatic_queries.owned_gowa_target(db, user.id, account_id)
        if account_id is not None
        else settings if meta else automatic_queries.configured_gowa_activation(db, user.id) or settings
    )
    return automatic_queries.status(db, user.id, target)


@settings_router.get("/automatic-sending/targets")
def automatic_sending_targets(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(automatic_transport_settings)],
) -> dict[str, object]:
    response.headers.update(NO_STORE)
    active = automatic_queries.configured_gowa_activation(db, user.id)
    return {
        "meta": settings is not None and settings.automatic_recipient is not None,
        "active_account_id": active.account_id if active else None,
        "gowa": [
            {"id": account.id, "label": account.display_name or account.phone_number}
            for account in list_whatsapp_accounts(db, user_id=user.id)
            if gowa_automatic_target(account) is not None
        ],
    }


@settings_router.patch("/automatic-sending")
def update_automatic_sending(
    preference: PreparationSettings,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(automatic_transport_settings)],
    account_id: Annotated[UUID | None, Query()] = None,
) -> AutomaticSendingStatus:
    response.headers.update(NO_STORE)
    with db.begin():
        target = (
            automatic_queries.owned_gowa_target(db, user.id, account_id)
            if preference.enabled and account_id is not None else settings
        )
        recipient = target.automatic_recipient if preference.enabled and target else None
        if preference.enabled and recipient is None:
            raise HTTPException(409, "Configure an authorized test recipient first", headers=NO_STORE)
        if not automatic_queries.set_enabled(
            db, user.id, recipient, gowa_account_id=account_id if recipient else None
        ):
            raise HTTPException(409, "Enable automatic reply preparation first", headers=NO_STORE)
        status = automatic_queries.status(db, user.id, target)
    logger.info("automatic_send_control user_id=%s enabled=%s", user.id, status.enabled)
    return status


@settings_router.post("/automatic-sending/stop")
def stop_automatic_sending(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(automatic_transport_settings)],
) -> AutomaticSendingStatus:
    response.headers.update(NO_STORE)
    with db.begin():
        batch_queries.stop_running_batch(db, user.id)
        automatic_queries.set_enabled(db, user.id, None, emergency=True)
        status = automatic_queries.status(db, user.id, settings)
    logger.info("automatic_send_control user_id=%s outcome=emergency_stop", user.id)
    return status


@router.get("/{conversation_id}/prepared-reply")
def get_prepared_reply(
    conversation_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PreparedReply:
    response.headers.update(NO_STORE)
    row = queries.current_preparation(db, user.id, conversation_id)
    if row is None:
        raise HTTPException(404, "Conversation not found", headers=NO_STORE)
    version, job = row
    if job is None or job.status == "idle":
        return PreparedReply()
    if job.read_version is not None and job.read_version != version:
        return PreparedReply()
    if job.message_id is not None and not queries.owns_unanswered_message(
        db,
        user.id,
        conversation_id,
        job.message_id,
    ):
        return PreparedReply()
    return PreparedReply(
        status=job.status,
        generation=str(job.generation),
        read_version=version,
        message_id=job.message_id,
        suggestion=SuggestedReply.model_validate(job.suggestion) if job.suggestion else None,
    )


def get_reply_guidance() -> dict[str, str]:
    try:
        return load_guidance(ReplyGuidanceSettings())
    except (ValidationError, GuidanceUnavailable):
        raise HTTPException(503, "Reply guidance unavailable", headers=NO_STORE) from None


@router.post(
    "/{conversation_id}/messages/{message_id}/reply-suggestion",
    dependencies=[Depends(limit_expensive)],
)
def suggest_inbox_reply(
    conversation_id: UUID,
    message_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    provider: Annotated[DeepSeekExtractor, Depends(get_deepseek)],
    sessions: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    guidance: Annotated[dict[str, str], Depends(get_reply_guidance)],
) -> SuggestedReply:
    response.headers.update(NO_STORE)
    try:
        return suggest_reply(
            sessions,
            provider,
            storage,
            guidance,
            user_id=user.id,
            conversation_id=conversation_id,
            message_id=message_id,
            on_demand=True,
        )
    except LookupError:
        raise HTTPException(404, "Message not found", headers=NO_STORE) from None
    except MessageUnavailable:
        raise HTTPException(
            409, "Customer message unavailable or changed", headers=NO_STORE
        ) from None
    except AIUnavailable:
        raise HTTPException(503, AI_UNAVAILABLE, headers=NO_STORE) from None
    except ExtractionError:
        raise HTTPException(502, AI_UNAVAILABLE, headers=NO_STORE) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Reply suggestion data unavailable", headers=NO_STORE) from None
