from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import nullcontext
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.assistance.schemas import AssistanceDetails, ResolveAssistanceRequest
from app.assistance.service import AssistanceNotFound, StaleAssistanceRevision, resolve_assistance
from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.conversations.history_service import (
    StaleReadVersion,
    get_conversation,
    get_conversation_history,
    get_message_history,
    mark_conversation_read,
)
from app.conversations.pagination import InvalidCursor
from app.conversations.schemas import (
    ConversationDetails,
    ConversationFilters,
    HistoryMessage,
    HistoryPage,
    HistoryPagination,
    MarkReadRequest,
    OutgoingMessage,
    SendResourceRequest,
    SendTextRequest,
)
from app.conversations.service import (
    ConversationNotFound,
    IdempotencyConflict,
    MessagingWindowClosed,
    OutdatedReply,
    OutgoingMessageForbidden,
    send_attachment,
    send_resource_attachment,
    send_text,
)
from app.core.admission import limit_expensive
from app.core.config import MediaSettings, WhatsAppSettings
from app.db.session import get_db
from app.operations.dispatch import RecoveryDispatchBlocked
from app.resource_library.service import LibraryNotFound
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import (
    MAX_MULTIPART_BYTES,
    InvalidMedia,
    MediaStorage,
    MediaTooLarge,
    safe_filename,
)
from app.whatsapp.media_dependencies import get_media_storage
from app.whatsapp.media_queries import owned_attachment
from app.whatsapp.voice import InvalidVoice, VoiceProcessingUnavailable

NO_STORE = {"Cache-Control": "no-store"}
MAX_MESSAGE_BODY_BYTES = 64 * 1024


class BoundedMessageRequest(Request):
    max_body_bytes = MAX_MESSAGE_BODY_BYTES

    async def stream(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in super().stream():
            size += len(chunk)
            if size > self.max_body_bytes:
                raise HTTPException(413, "Message request too large", headers=NO_STORE)
            yield chunk


class MessageRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                bounded = BoundedMessageRequest(request.scope, receive=request.receive)
                if self.name == "send_media_message":
                    bounded.max_body_bytes = min(
                        MAX_MULTIPART_BYTES, MediaSettings().max_upload_bytes + 64 * 1024
                    )
                response = await handler(bounded)
                response.headers.update(NO_STORE)
                return response
            except RequestValidationError:
                detail = (
                    "Invalid message request"
                    if self.name in {"send_message", "send_saved_resource"}
                    else "Invalid conversation request"
                )
                raise HTTPException(422, detail, headers=NO_STORE) from None
            except InvalidCursor:
                raise HTTPException(422, "Invalid pagination cursor", headers=NO_STORE) from None
            except ConversationNotFound:
                raise HTTPException(404, "Conversation not found", headers=NO_STORE) from None
            except AssistanceNotFound:
                raise HTTPException(404, "Assistance not found", headers=NO_STORE) from None
            except StaleAssistanceRevision:
                raise HTTPException(
                    409, "Assistance changed; refresh before resolving", headers=NO_STORE
                ) from None
            except LibraryNotFound as error:
                raise HTTPException(404, str(error), headers=NO_STORE) from None
            except StaleReadVersion:
                raise HTTPException(
                    409,
                    "New messages arrived; refresh the conversation before marking it read",
                    headers=NO_STORE,
                ) from None
            except SQLAlchemyError:
                raise HTTPException(503, "Message storage unavailable", headers=NO_STORE) from None
            except RecoveryDispatchBlocked:
                raise HTTPException(
                    503, "Sending is paused for recovery reconciliation", headers=NO_STORE
                ) from None
            except OutgoingMessageForbidden:
                raise HTTPException(
                    403,
                    "Sending is restricted to the configured WhatsApp test account and recipient",
                    headers=NO_STORE,
                ) from None
            except MessagingWindowClosed:
                raise HTTPException(
                    409,
                    "The WhatsApp 24-hour messaging window is closed",
                    headers=NO_STORE,
                ) from None
            except IdempotencyConflict:
                raise HTTPException(
                    409,
                    "Idempotency-Key already used for different content",
                    headers=NO_STORE,
                ) from None
            except OutdatedReply:
                raise HTTPException(
                    412,
                    "A new customer message arrived. Review a fresh reply before sending.",
                    headers=NO_STORE,
                ) from None

        return handle


router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"], route_class=MessageRoute)


def get_send_settings() -> WhatsAppSettings | None:
    try:
        settings = WhatsAppSettings()
    except ValidationError:
        settings = None
    if settings is not None and settings.outbound_enabled:
        return settings
    try:
        gowa = GoWASettings()
        if gowa.enabled and gowa.outbound_enabled:
            return None
    except (ValidationError, SettingsError):
        pass
    detail = "WhatsApp sending is disabled" if settings is not None else "WhatsApp sending unavailable"
    raise HTTPException(503, detail, headers=NO_STORE)


@router.get("")
def list_conversations(
    filters: Annotated[ConversationFilters, Query()],
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> HistoryPage[ConversationDetails]:
    return get_conversation_history(db, user_id=user.id, filters=filters)


@router.get("/{conversation_id}")
def conversation_details(
    conversation_id: UUID,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ConversationDetails:
    return get_conversation(db, user_id=user.id, conversation_id=conversation_id)


@router.post("/{conversation_id}/assistance/resolve")
def resolve_conversation_assistance(
    conversation_id: UUID,
    payload: ResolveAssistanceRequest,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> AssistanceDetails:
    return resolve_assistance(
        db, user_id=user.id, conversation_id=conversation_id, revision=payload.revision
    )


@router.get("/{conversation_id}/messages")
def list_conversation_messages(
    conversation_id: UUID,
    response: Response,
    pagination: Annotated[HistoryPagination, Query()],
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> HistoryPage[HistoryMessage]:
    response.headers.update(NO_STORE)
    return get_message_history(
        db, user_id=user.id, conversation_id=conversation_id, pagination=pagination
    )


@router.post("/{conversation_id}/read", status_code=204)
def mark_read(
    conversation_id: UUID,
    payload: MarkReadRequest,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    mark_conversation_read(
        db, user_id=user.id, conversation_id=conversation_id, read_version=payload.read_version
    )


@router.post(
    "/{conversation_id}/messages",
    status_code=201,
    responses={status: {"model": OutgoingMessage} for status in (200, 202, 502)},
)
def send_message(
    conversation_id: UUID,
    payload: SendTextRequest,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(get_send_settings)],
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> OutgoingMessage:
    with (WhatsAppCloudClient(settings) if settings is not None else nullcontext()) as client:
        message, created = send_text(
            db,
            client,
            settings,
            user_id=user.id,
            conversation_id=conversation_id,
            key=key,
            content=payload.content,
            **(
                {"resource_item_ids": payload.resource_item_ids}
                if payload.resource_item_ids
                else {}
            ),
            **(
                {"expected_read_version": payload.expected_read_version}
                if payload.expected_read_version is not None
                else {}
            ),
        )
    return _send_response(response, message, created)


@router.post(
    "/{conversation_id}/messages/media",
    status_code=201,
    responses={status: {"model": OutgoingMessage} for status in (200, 202, 502)},
    dependencies=[Depends(limit_expensive)],
)
def send_media_message(
    conversation_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(get_send_settings)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
    file: Annotated[UploadFile, File()],
    caption: Annotated[str | None, Form(max_length=1024)] = None,
    voice: Annotated[bool, Form()] = False,
) -> OutgoingMessage:
    caption = caption if caption and caption.strip() else None
    try:
        with storage.temporary() as path:
            media = storage.stage_upload(
                file.file,
                path,
                mime=file.content_type or "",
                name=file.filename,
                voice=voice,
            )
            if caption is not None and "\0" in caption:
                raise InvalidMedia("Captions cannot contain null characters.")
            if caption is not None and media.type == "audio":
                raise InvalidMedia("Captions are only supported for images, videos and documents.")
            with (WhatsAppCloudClient(settings) if settings is not None else nullcontext()) as client:
                message, created = send_attachment(
                    db,
                    client,
                    settings,
                    storage,
                    user_id=user.id,
                    conversation_id=conversation_id,
                    key=key,
                    media=media,
                    caption=caption,
                )
    except MediaTooLarge as error:
        raise HTTPException(413, str(error), headers=NO_STORE) from None
    except InvalidVoice as error:
        raise HTTPException(422, str(error), headers=NO_STORE) from None
    except VoiceProcessingUnavailable:
        raise HTTPException(
            503, "Voice processing is unavailable on the backend.", headers=NO_STORE
        ) from None
    except InvalidMedia as error:
        raise HTTPException(415, str(error), headers=NO_STORE) from None
    except OSError:
        raise HTTPException(503, "Media storage unavailable", headers=NO_STORE) from None
    return _send_response(response, message, created)


@router.post(
    "/{conversation_id}/messages/resource",
    status_code=201,
    responses={status: {"model": OutgoingMessage} for status in (200, 202, 502)},
)
def send_saved_resource(
    conversation_id: UUID,
    payload: SendResourceRequest,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[WhatsAppSettings | None, Depends(get_send_settings)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> OutgoingMessage:
    try:
        with (WhatsAppCloudClient(settings) if settings is not None else nullcontext()) as client:
            message, created = send_resource_attachment(
                db,
                client,
                settings,
                storage,
                user_id=user.id,
                conversation_id=conversation_id,
                key=key,
                item_id=payload.item_id,
                **(
                    {"expected_read_version": payload.expected_read_version}
                    if payload.expected_read_version is not None
                    else {}
                ),
            )
    except (InvalidMedia, OSError):
        raise HTTPException(503, "Resource media unavailable", headers=NO_STORE) from None
    return _send_response(response, message, created)


@router.get("/attachments/{attachment_id}/content", response_class=FileResponse)
def attachment_content(
    attachment_id: UUID,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    download: bool = False,
) -> FileResponse:
    attachment = owned_attachment(db, user_id=user.id, attachment_id=attachment_id)
    if attachment is None:
        raise HTTPException(404, "Attachment not found", headers=NO_STORE)
    if attachment.download_after is not None:
        raise HTTPException(409, "Attachment download is pending", headers=NO_STORE)
    path = storage.path(attachment_id)
    if (attachment.storage_path != attachment_id.hex or not attachment.mime_type
        or not storage.available_file(attachment_id, attachment.mime_type)):
        raise HTTPException(404, "Attachment unavailable", headers=NO_STORE)
    mime = attachment.mime_type
    try:
        filename = safe_filename(attachment.filename, mime)
    except InvalidMedia:
        raise HTTPException(404, "Attachment unavailable", headers=NO_STORE) from None
    return FileResponse(
        path,
        media_type=mime,
        filename=filename,
        content_disposition_type="attachment"
        if download or mime == "application/pdf"
        else "inline",
        headers={**NO_STORE, "X-Content-Type-Options": "nosniff"},
    )


def _send_response(response: Response, message: OutgoingMessage, created: bool) -> OutgoingMessage:
    if not created:
        response.status_code = 200
    elif message.status == "pending":
        response.status_code = 202
    elif message.status == "failed":
        response.status_code = 502
    return message
