from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.orm import Session

from app.conversations.models import Message, MessageAttachment, MessageStatus
from app.conversations.queries import (
    CUSTOMER_SERVICE_WINDOW,
    get_outgoing_by_key,
    get_outgoing_target,
    insert_pending_message,
    latest_inbound_at,
    link_waiting_replies,
    lock_inbound_version,
    lock_outgoing_for_delivery,
    lock_outgoing_message,
    outgoing_status_exists,
    record_outgoing_activity,
)
from app.conversations.schemas import OutgoingMessage, OutgoingStatus
from app.core.config import WhatsAppSettings
from app.operations.config import operations_settings
from app.operations.dispatch import require_dispatch_clearance
from app.realtime.schemas import (
    ConversationEvent,
    ConversationEventData,
    MessageEvent,
    MessageEventData,
)
from app.realtime.service import EventBatch, event_transaction
from app.reply_suggestions.automatic_queries import lock_contact, stop_for_failed_delivery
from app.resource_library.models import MessageResourceItem
from app.resource_library.service import lock_shareable_file, verify_shareable_text
from app.whatsapp.automatic_target import (
    AutomaticSettings,
    GoWAAutomaticTarget,
    gowa_automatic_target,
    production_recipient,
)
from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, provider_message_id, send_message_id
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaFile, MediaStorage
from app.whatsapp.media_queries import owned_attachment
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.provider import MessagingProvider
from app.whatsapp.schemas import DELIVERY_STATUSES, WebhookStatus

STATUS_ORDER = {"pending": 0, "sent": 1, "failed": 2, "delivered": 3, "read": 4}


class ConversationNotFound(Exception):
    pass


class OutgoingMessageForbidden(Exception):
    pass


class MessagingWindowClosed(Exception):
    pass


class IdempotencyConflict(Exception):
    pass


class OutdatedReply(Exception):
    pass


class AutomaticDispatchBlocked(Exception):
    pass


type DispatchGuard = Callable[[Session, bool], None]


@contextmanager
def _dispatch(db: Session, guard: DispatchGuard | None):
    if guard is None and not operations_settings().enforce_dispatch_hold:
        yield
    else:
        # Hold the authorization and inbox locks through the bounded provider request.
        with db.begin():
            require_dispatch_clearance(db, lock=True)
            if guard is not None:
                guard(db, True)
            yield


def _replay(
    message: Message,
    content: str | None,
    message_type: str | None,
    signature: dict[str, object] | None,
) -> OutgoingMessage:
    if (
        message.content != content
        or (message_type is not None and message.message_type != message_type)
        or (message.provider_metadata or {}).get("upload") != signature
    ):
        raise IdempotencyConflict
    return OutgoingMessage.model_validate(message)


def send_text(
    db: Session,
    client: MessagingProvider | None,
    settings: AutomaticSettings | None,
    *,
    user_id: UUID,
    conversation_id: UUID,
    key: UUID,
    content: str,
    resource_item_ids: tuple[UUID, ...] = (),
    expected_read_version: int | None = None,
    dispatch_guard: DispatchGuard | None = None,
) -> tuple[OutgoingMessage, bool]:
    return _send_outgoing(
        db,
        client,
        settings,
        user_id=user_id,
        conversation_id=conversation_id,
        key=key,
        content=content,
        resource_text_ids=tuple(sorted(set(resource_item_ids))),
        expected_read_version=expected_read_version,
        dispatch_guard=dispatch_guard,
    )


def send_attachment(
    db: Session,
    client: MessagingProvider | None,
    settings: AutomaticSettings | None,
    storage: MediaStorage,
    *,
    user_id: UUID,
    conversation_id: UUID,
    key: UUID,
    media: MediaFile,
    caption: str | None,
) -> tuple[OutgoingMessage, bool]:
    return _send_outgoing(
        db,
        client,
        settings,
        user_id=user_id,
        conversation_id=conversation_id,
        key=key,
        content=caption,
        media=media,
        storage=storage,
    )


def send_resource_attachment(
    db: Session,
    client: MessagingProvider | None,
    settings: AutomaticSettings | None,
    storage: MediaStorage,
    *,
    user_id: UUID,
    conversation_id: UUID,
    key: UUID,
    item_id: UUID,
    expected_read_version: int | None = None,
    dispatch_guard: DispatchGuard | None = None,
    automatic_send_id: UUID | None = None,
) -> tuple[OutgoingMessage, bool]:
    return _send_outgoing(
        db,
        client,
        settings,
        user_id=user_id,
        conversation_id=conversation_id,
        key=key,
        content=None,
        storage=storage,
        resource_item_id=item_id,
        expected_read_version=expected_read_version,
        dispatch_guard=dispatch_guard,
        automatic_send_id=automatic_send_id,
    )


def _send_outgoing(
    db: Session,
    client: MessagingProvider | None,
    settings: AutomaticSettings | None,
    *,
    user_id: UUID,
    conversation_id: UUID,
    key: UUID,
    content: str | None,
    media: MediaFile | None = None,
    storage: MediaStorage | None = None,
    resource_item_id: UUID | None = None,
    resource_text_ids: tuple[UUID, ...] = (),
    expected_read_version: int | None = None,
    dispatch_guard: DispatchGuard | None = None,
    automatic_send_id: UUID | None = None,
) -> tuple[OutgoingMessage, bool]:
    message_type = media.type if media else "text"
    signature = None
    if resource_item_id is not None:
        signature = {"resource_item_id": str(resource_item_id)}
    elif resource_text_ids:
        signature = {"resource_text_ids": [str(item_id) for item_id in resource_text_ids]}
    elif media:
        signature = {
            "sha256": media.source_sha256 or media.sha256,
            "mime": media.mime,
            "filename": media.filename,
            "voice": media.voice,
        }
    attachment_id = None
    gowa = None
    scope = {"user_id": user_id, "conversation_id": conversation_id}
    with event_transaction(db) as events:
        if dispatch_guard is not None:
            dispatch_guard(db, False)
            current_version = expected_read_version
        else:
            # Manual reservations and automatic dispatch share the same inbox lock.
            current_version = lock_inbound_version(db, **scope)
        target = get_outgoing_target(db, **scope)
        if target is None:
            raise ConversationNotFound
        existing = get_outgoing_by_key(db, **scope, key=key)
        if existing is not None:
            replay_type = None if resource_item_id is not None else message_type
            return _replay(existing, content, replay_type, signature), False
        require_dispatch_clearance(db)

        account, contact = target
        if not account.is_active:
            raise OutgoingMessageForbidden
        if account.provider == "gowa":
            try:
                config = GoWASettings()
            except (ValidationError, SettingsError):
                raise OutgoingMessageForbidden from None
            slot = account.phone_number_id.removeprefix("gowa:")
            device = config.devices.get(slot)
            if (
                not config.enabled or not config.outbound_enabled or device is None
                or not account.gowa_jid
            ):
                raise OutgoingMessageForbidden
            production = isinstance(settings, GoWAAutomaticTarget) and settings.production
            if (dispatch_guard is not None or automatic_send_id is not None or production) and (
                dispatch_guard is None or not isinstance(settings, GoWAAutomaticTarget)
                or gowa_automatic_target(account, config, production=production) != settings
            ):
                raise OutgoingMessageForbidden
            commercial_manual = dispatch_guard is None and automatic_send_id is None and device.commercial_manual_replies
            if production or commercial_manual:
                credentials = device.commercial_credentials()
                if (credentials is None or not config.base_url.startswith("https://")
                        or account.gowa_jid != f"{account.phone_number}@s.whatsapp.net"):
                    raise OutgoingMessageForbidden
                recipient = production_recipient(db, account, contact)
                device = credentials
            else:
                recipient = device.authorized_recipient if contact.phone_number == device.authorized_recipient else None
            if not recipient:
                raise OutgoingMessageForbidden
            if production or commercial_manual:
                gowa_guard = dispatch_guard
                bound_account_id = account.id
                bound_jid = account.gowa_jid

                def check_commercial_destination(session: Session, dispatching: bool) -> None:
                    if gowa_guard is not None:
                        gowa_guard(session, dispatching)
                    else:
                        lock_contact(session, **scope)
                        lock_inbound_version(session, **scope)
                        inbound = latest_inbound_at(session, **scope)
                        clock = datetime.now(UTC)
                        if inbound is None or not clock - CUSTOMER_SERVICE_WINDOW < inbound <= clock:
                            raise AutomaticDispatchBlocked("window_closed")
                    latest = get_outgoing_target(session, **scope)
                    if (latest is None or not latest[0].is_active or latest[0].id != bound_account_id
                            or latest[0].gowa_jid != bound_jid
                            or production_recipient(session, *latest) != recipient):
                        raise AutomaticDispatchBlocked("unauthorized")

                dispatch_guard = check_commercial_destination
            gowa = (config.base_url, slot, device, account.gowa_jid, recipient)
        elif (
            client is None or not isinstance(settings, WhatsAppSettings)
            or account.waba_id != settings.waba_id
            or account.phone_number_id != settings.phone_number_id
            or contact.whatsapp_id != settings.authorized_recipient
        ):
            raise OutgoingMessageForbidden
        if expected_read_version is not None and current_version != expected_read_version:
            raise OutdatedReply
        now = datetime.now(UTC)
        inbound_at = latest_inbound_at(db, **scope)
        if inbound_at is None or not now - CUSTOMER_SERVICE_WINDOW < inbound_at <= now:
            raise MessagingWindowClosed

        if resource_item_id is not None:
            assert storage is not None
            media = lock_shareable_file(db, user_id, resource_item_id, storage)
            message_type = media.type
        elif resource_text_ids:
            verify_shareable_text(db, user_id, resource_text_ids)

        message = insert_pending_message(
            db,
            **scope,
            key=key,
            content=content,
            timestamp=now,
            message_type=message_type,
            provider_metadata={"upload": signature} if signature else None,
            automatic_send_id=automatic_send_id,
        )
        if message is None:
            # A concurrent request reserved the key and committed before this insert returned.
            existing = get_outgoing_by_key(db, **scope, key=key)
            if existing is None:
                raise IdempotencyConflict
            return _replay(existing, content, message_type, signature), False
        message_id = message.id
        if gowa is not None:
            raw_id = send_message_id(gowa[3], message_id)
            message.whatsapp_message_id = provider_message_id(account.id, contact.whatsapp_id, raw_id)
            message.provider_metadata = (message.provider_metadata or {}) | {"gowa": {"id": raw_id}}
        source_ids = (resource_item_id,) if resource_item_id is not None else resource_text_ids
        for source_id in source_ids:
            db.add(
                MessageResourceItem(
                    **scope,
                    message_id=message_id,
                    resource_item_id=source_id,
                )
            )
        if media is not None and storage is not None:
            attachment_id = uuid4()
            db.add(
                MessageAttachment(
                    id=attachment_id,
                    user_id=user_id,
                    message_id=message_id,
                    media_type=media.type,
                    mime_type=media.mime,
                    filename=media.filename,
                    file_size=media.size,
                    storage_path=attachment_id.hex,
                )
            )
        db.add(
            MessageStatus(
                user_id=user_id, message_id=message_id, status="pending", event_timestamp=now
            )
        )
        events.append(
            (
                user_id,
                MessageEvent(
                    type="message.status_updated",
                    data=MessageEventData(
                        conversation_id=conversation_id,
                        message_id=message_id,
                        idempotency_key=key,
                        status="pending",
                    ),
                ),
            )
        )
        events.append(
            (
                user_id,
                ConversationEvent(
                    type="conversation.updated",
                    data=ConversationEventData(conversation_id=conversation_id),
                ),
            )
        )
        if media is not None and storage is not None and attachment_id is not None:
            # Validate all pending writes before promoting the temporary file.
            # Keep it in place if the subsequent commit outcome is unknown.
            db.flush()
            destination = storage.path(attachment_id)
            if resource_item_id is None:
                media.path.replace(destination)
            else:
                # The library file is immutable. Give the sent message its own
                # link so editing or deleting the library item cannot remove it.
                destination.hardlink_to(media.path)

    # The durable reservation is committed before the request leaves the process.
    uploading = media is not None and gowa is None
    try:
        transport = (
            GoWAClient(*gowa[:3], jid=gowa[3], recipient=gowa[4])
            if gowa is not None else nullcontext(client)
        )
        with transport as provider:
            assert provider is not None
            if media is not None and storage is not None and attachment_id is not None:
                stored = replace(media, path=storage.path(attachment_id))
                media_id = provider.upload_media(stored)
                if media_id is not None:
                    with db.begin():
                        attachment = owned_attachment(db, user_id=user_id, attachment_id=attachment_id)
                        if attachment is None:
                            raise OSError("Stored attachment is no longer available.")
                        attachment.media_id = media_id
                uploading = False
                with _dispatch(db, dispatch_guard):
                    provider_id = provider.send_media(
                        stored, media_id, caption=content, message_id=message_id
                    )
            else:
                with _dispatch(db, dispatch_guard):
                    provider_id = provider.send_text(content or "", message_id=message_id)
    except (WhatsAppAPIError, OSError, AutomaticDispatchBlocked) as error:
        cancelled = isinstance(error, AutomaticDispatchBlocked)
        with event_transaction(db) as events:
            message = lock_outgoing_message(db, **scope, message_id=message_id)
            if message.status == "pending" and (
                cancelled
                or uploading
                or (isinstance(error, WhatsAppAPIError) and _is_definite_rejection(error))
            ):
                details: dict[str, object] = {"stage": "upload"} if uploading else {}
                if cancelled:
                    details = {"stage": "automatic_dispatch_cancelled"}
                if isinstance(error, WhatsAppAPIError):
                    details.update(
                        {
                            "http_status": error.status_code,
                            "meta_code": error.code,
                            "meta_subcode": error.subcode,
                        }
                    )
                _record_status(
                    db,
                    message,
                    "failed",
                    datetime.now(UTC),
                    details,
                    events=events,
                )
            # No resend after a timeout, transport error or uncertain response. A
            # signed delivery event can recover the provider ID using the callback ID.
            result = OutgoingMessage.model_validate(message)
        if cancelled:
            raise
        return result, True

    with event_transaction(db) as events:
        message = lock_outgoing_message(db, **scope, message_id=message_id)
        if message.whatsapp_message_id is None:
            _bind_provider_id(db, message, provider_id)
        if message.status == "pending":
            _record_status(db, message, "sent", datetime.now(UTC), events=events)
        return OutgoingMessage.model_validate(message), True


def _is_definite_rejection(error: WhatsAppAPIError) -> bool:
    status = error.status_code
    return error.code is not None and status is not None and 400 <= status < 500 and status != 408


def apply_delivery_status(
    db: Session,
    account: WhatsAppAccount,
    event: WebhookStatus,
    *,
    events: EventBatch | None = None,
) -> None:
    if event.status not in DELIVERY_STATUSES:
        return
    try:
        callback_id = (
            UUID(event.biz_opaque_callback_data) if event.biz_opaque_callback_data else None
        )
    except ValueError:
        callback_id = None
    message = lock_outgoing_for_delivery(
        db,
        user_id=account.user_id,
        account_id=account.id,
        provider_id=event.id,
        callback_id=callback_id,
        recipient_id=event.recipient_id,
    )
    if message is None:
        return
    if message.whatsapp_message_id is None:
        _bind_provider_id(db, message, event.id)
    if outgoing_status_exists(
        db,
        user_id=message.user_id,
        message_id=message.id,
        status=event.status,
        timestamp=event.timestamp,
    ):
        return
    details = {"meta_codes": [error.code for error in event.errors]} if event.errors else None
    previous = message.status
    _record_status(db, message, event.status, event.timestamp, details, events=events)
    if previous != "failed" and message.status == "failed":
        stop_for_failed_delivery(db, message)


def _bind_provider_id(db: Session, message: Message, provider_id: str) -> None:
    message.whatsapp_message_id = provider_id
    link_waiting_replies(
        db,
        user_id=message.user_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        whatsapp_message_id=provider_id,
    )


def _record_status(
    db: Session,
    message: Message,
    status: OutgoingStatus,
    timestamp: datetime,
    error_details: dict[str, object] | None = None,
    *,
    events: EventBatch | None = None,
) -> None:
    db.add(
        MessageStatus(
            user_id=message.user_id,
            message_id=message.id,
            status=status,
            event_timestamp=timestamp,
            error_details=error_details,
        )
    )
    previous = message.status
    if STATUS_ORDER[status] <= STATUS_ORDER.get(previous, -1):
        return
    accepted = status in ("sent", "delivered", "read")
    activity_changed = previous in ("pending", "failed") and accepted
    if activity_changed:
        record_outgoing_activity(
            db,
            user_id=message.user_id,
            conversation_id=message.conversation_id,
            timestamp=message.message_timestamp,
        )
    message.status = status
    if events is None:
        return

    data = MessageEventData(
        conversation_id=message.conversation_id,
        message_id=message.id,
        idempotency_key=message.idempotency_key,
        status=status,
    )
    if previous == "pending" and accepted:
        events.append((message.user_id, MessageEvent(type="message.sent", data=data)))
    if status != "sent":
        events.append((message.user_id, MessageEvent(type="message.status_updated", data=data)))
    if activity_changed:
        events.append(
            (
                message.user_id,
                ConversationEvent(
                    type="conversation.updated",
                    data=ConversationEventData(conversation_id=message.conversation_id),
                ),
            )
        )
