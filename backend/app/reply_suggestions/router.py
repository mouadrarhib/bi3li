from logging import getLogger
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.router import provider_settings
from app.ai_admin.service import AI_UNAVAILABLE
from app.auth.dependencies import SESSION_COOKIE, get_auth_settings, get_current_user
from app.auth.models import User
from app.auth.schemas import UserProfile
from app.auth.service import InvalidSessionError, RecentMFARequiredError, authorize_recent_mfa
from app.core.admission import limit_expensive
from app.core.config import AuthSettings, ReplyGuidanceSettings, WhatsAppSettings
from app.customer_intelligence.provider import AIUnavailable, DeepSeekExtractor, ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.db.session import get_db, get_session_factory
from app.operations.dispatch import RecoveryDispatchBlocked, require_dispatch_clearance
from app.reply_suggestions import automatic_queries, batch_queries, queries
from app.reply_suggestions.guidance import GuidanceUnavailable, load_guidance
from app.reply_suggestions.production import production_ai_blocker
from app.reply_suggestions.schemas import (
    AutomaticSendingStatus,
    PreparationSettings,
    PreparedReply,
    ProductionSendingAccount,
    ProductionSendingAuthorization,
    ProductionSendingStatus,
    SuggestedReply,
)
from app.reply_suggestions.service import suggest_reply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.automatic_target import gowa_automatic_target
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage
from app.whatsapp.queries import get_whatsapp_account, list_whatsapp_accounts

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
    accounts = list_whatsapp_accounts(db, user_id=user.id)
    meta_number = next((
        account.phone_number for account in accounts
        if settings is not None and account.provider == "meta" and account.is_active
        and account.waba_id == settings.waba_id and account.phone_number_id == settings.phone_number_id
    ), None)
    return {
        "meta": settings is not None and settings.automatic_recipient is not None,
        "meta_phone_number": meta_number,
        "active_account_id": active.account_id if active and not active.production else None,
        "gowa": [
            {"id": account.id, "label": account.display_name or account.phone_number,
             "phone_number": account.phone_number}
            for account in accounts
            if gowa_automatic_target(account) is not None
        ],
    }


def _production_gowa_settings() -> GoWASettings | None:
    try:
        return GoWASettings()
    except (ValidationError, SettingsError):
        return None


@settings_router.get("/automatic-sending/production")
def production_sending_status(
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ProductionSendingStatus:
    response.headers.update(NO_STORE)
    config = _production_gowa_settings()
    owner = db.get(User, user.id)
    holds_dispatch = False
    try:
        require_dispatch_clearance(db)
    except RecoveryDispatchBlocked:
        holds_dispatch = True
    return ProductionSendingStatus(
        ai_blocker=production_ai_blocker(db, user.id, provider_settings(), check_remaining=True),
        recovery_hold=holds_dispatch,
        accounts=[
            ProductionSendingAccount(
                id=account.id,
                phone_number=account.phone_number,
                binding_verified=account.is_active and account.gowa_jid == f"{account.phone_number}@s.whatsapp.net",
                outbound_enabled=bool(
                    config and config.enabled and config.outbound_enabled
                    and account.phone_number_id.removeprefix("gowa:") in config.devices
                ),
                production_configured=config is not None and gowa_automatic_target(
                    account, config, production=True,
                ) is not None,
                authorized=bool(owner and owner.auto_send_started_at and owner.auto_send_recipient is None
                                and owner.auto_send_gowa_account_id == account.id),
            )
            for account in list_whatsapp_accounts(db, user_id=user.id) if account.provider == "gowa"
        ],
    )


@settings_router.patch(
    "/automatic-sending/production/{account_id}", status_code=204, dependencies=[Depends(limit_expensive)],
)
def authorize_production_sending(
    account_id: UUID,
    preference: ProductionSendingAuthorization,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> Response:
    try:
        with db.begin():
            account = get_whatsapp_account(db, user_id=user.id, account_id=account_id)
            if account is None or account.provider != "gowa":
                raise HTTPException(404, "WhatsApp account not found", headers=NO_STORE)
            if preference.enabled:
                if not preference.confirm:
                    raise HTTPException(400, "Explicit production authorization required", headers=NO_STORE)
                _, owner, _ = authorize_recent_mfa(
                    db, token, auth.session_idle_timeout_seconds, auth.recent_mfa_seconds,
                )
                if owner.id != user.id:
                    raise InvalidSessionError
                if not owner.auto_prepare_replies:
                    raise HTTPException(409, "Enable automatic reply preparation first", headers=NO_STORE)
                config = _production_gowa_settings()
                target = gowa_automatic_target(account, config, production=True) if config else None
                if config is None or target is None:
                    raise HTTPException(409, "Secure GoWA production sending is not configured", headers=NO_STORE)
                require_dispatch_clearance(db)
                blocker = production_ai_blocker(db, user.id, provider_settings(), check_remaining=True)
                if blocker:
                    raise HTTPException(409, blocker, headers=NO_STORE)
                credentials = config.devices[target.slot].production_credentials()
                assert credentials is not None
                with GoWAClient(config.base_url, target.slot, credentials, jid=target.jid) as client:
                    client.connected_status()
                automatic_queries.set_enabled(db, user.id, None, gowa_account_id=account.id)
            else:
                owner = db.get(User, user.id, with_for_update=True)
                if owner and owner.auto_send_gowa_account_id == account.id and owner.auto_send_recipient is None:
                    automatic_queries.set_enabled(db, user.id, None)
    except InvalidSessionError:
        raise HTTPException(401, "Authentication required", headers=NO_STORE) from None
    except RecentMFARequiredError:
        raise HTTPException(403, "Sign in again with your authenticator", headers=NO_STORE) from None
    except RecoveryDispatchBlocked:
        raise HTTPException(409, "The recovery hold blocks sending", headers=NO_STORE) from None
    except (GoWAConnectionError, WhatsAppAPIError):
        raise HTTPException(409, "Could not verify the paired GoWA connection", headers=NO_STORE) from None
    return Response(status_code=204, headers=NO_STORE)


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
