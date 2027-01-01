from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.auth.queries import get_user_by_email
from app.contacts.queries import upsert_whatsapp_contact
from app.conversations.models import Message, MessageAttachment
from app.conversations.queries import (
    CUSTOMER_SERVICE_WINDOW,
    find_reply_target,
    get_or_create_conversation,
    insert_incoming_message,
    link_waiting_replies,
    record_incoming_activity,
)
from app.conversations.service import apply_delivery_status
from app.core.config import WhatsAppSettings, normalize_international_number
from app.customer_data.queries import delivery_fingerprint, erased_delivery_fingerprints
from app.customer_intelligence.job_queries import analyzable_text, enqueue_intelligence
from app.realtime.schemas import (
    ConversationEvent,
    ConversationEventData,
    MessageEvent,
    MessageEventData,
)
from app.realtime.service import event_transaction
from app.reply_suggestions.queries import enqueue_preparation
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.media import SUPPORTED_MEDIA_TYPES
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.queries import (
    has_whatsapp_association,
    insert_whatsapp_account,
    resolve_webhook_account,
)
from app.whatsapp.schemas import IncomingBatch, NormalizedInbound, WebhookMessage, WebhookStatus


class DuplicateIncomingMessage(Exception):
    pass


class WhatsAppAssociationError(Exception):
    pass


def check_connection(settings: WhatsAppSettings, client: WhatsAppCloudClient) -> str | None:
    account = client.get_business_account()
    if account.id != settings.waba_id:
        return "META_WABA_ID differs from the account ID returned by Meta."

    for phone in client.list_phone_numbers():
        if phone.id != settings.phone_number_id:
            continue
        try:
            display_number = normalize_international_number(phone.display_phone_number)
        except ValueError:
            raise WhatsAppAPIError("Read the display number", "response") from None
        if display_number != settings.display_number:
            return "META_DISPLAY_NUMBER differs from the display number returned by Meta."
        return None

    return "META_PHONE_NUMBER_ID was not found under the configured META_WABA_ID."


def associate_account(db: Session, settings: WhatsAppSettings, email: str) -> None:
    with db.begin():
        user = get_user_by_email(db, email)
        if user is None or not user.is_active:
            raise WhatsAppAssociationError("No active user was found for that email.")
        identity = {
            "user_id": user.id,
            "waba_id": settings.waba_id,
            "phone_number_id": settings.phone_number_id,
            "phone_number": settings.display_number,
        }
        if not insert_whatsapp_account(db, **identity) and not has_whatsapp_association(
            db, **identity
        ):
            raise WhatsAppAssociationError(
                "This phone number ID already has a conflicting or inactive association."
            )


def process_incoming_batches(db: Session, batches: list[tuple[str, IncomingBatch]]) -> None:
    if not any(batch.messages for _, batch in batches):
        return

    with event_transaction(db) as events:
        accounts: dict[tuple[str, str], WhatsAppAccount | None] = {}
        pending: list[tuple[WhatsAppAccount, WebhookMessage, str | None]] = []
        for waba_id, batch in batches:
            if not batch.messages:
                continue
            phone_number_id = batch.metadata.phone_number_id
            key = waba_id, phone_number_id
            if key not in accounts:
                accounts[key] = resolve_webhook_account(
                    db, waba_id=waba_id, phone_number_id=phone_number_id
                )
            account = accounts[key]
            if account is None:
                continue
            names = {
                contact.wa_id: contact.profile.name
                for contact in batch.contacts
                if contact.profile is not None
            }
            for event in batch.messages:
                if event.type == "text" or event.media is not None:
                    pending.append((account, event, names.get(event.sender)))

        # Acquire contact write locks in a consistent order across overlapping batches.
        pending.sort(
            key=lambda item: (
                item[0].user_id,
                item[1].sender,
                item[0].id,
                item[1].timestamp,
                item[1].id,
            )
        )
        fingerprints = [delivery_fingerprint(account.id, event.id) for account, event, _ in pending]
        suppressed = erased_delivery_fingerprints(db, fingerprints)
        for (account, event, profile_name), fingerprint in zip(pending, fingerprints, strict=True):
            if fingerprint in suppressed:
                continue
            try:
                with db.begin_nested():
                    conversation_id, message_id, created = persist_incoming_message(
                        db, account, event, profile_name
                    )
            except DuplicateIncomingMessage:
                # Roll back even the contact and conversation changes for a replay.
                continue
            events.append(
                (
                    account.user_id,
                    ConversationEvent(
                        type="conversation.created" if created else "conversation.updated",
                        data=ConversationEventData(conversation_id=conversation_id),
                    ),
                )
            )
            events.append(
                (
                    account.user_id,
                    MessageEvent(
                        type="message.received",
                        data=MessageEventData(
                            conversation_id=conversation_id,
                            message_id=message_id,
                            status="received",
                        ),
                    ),
                )
            )


def process_status_batches(db: Session, batches: list[tuple[str, IncomingBatch]]) -> None:
    pending: dict[tuple[str, str], list[WebhookStatus]] = {}
    for waba_id, batch in batches:
        if batch.statuses:
            pending.setdefault((waba_id, batch.metadata.phone_number_id), []).extend(batch.statuses)
    if not pending:
        return

    with event_transaction(db) as events:
        # Serialize changes to each message while taking locks in a consistent order.
        for waba_id, phone_number_id in sorted(pending):
            account = resolve_webhook_account(db, waba_id=waba_id, phone_number_id=phone_number_id)
            if account is None:
                continue
            for event in sorted(pending[waba_id, phone_number_id], key=lambda event: event.id):
                apply_delivery_status(db, account, event, events=events)


def is_late_webhook(timestamp: datetime) -> bool:
    # A previously unseen replay outside the customer service window is inbox history.
    return timestamp <= datetime.now(UTC) - CUSTOMER_SERVICE_WINDOW


def persist_incoming_message(
    db: Session, account: WhatsAppAccount, event: WebhookMessage | NormalizedInbound,
    profile_name: str | None, *, contact_id: UUID | None = None, recovered: bool = False,
    transport_metadata: dict[str, object] | None = None,
) -> tuple[UUID, UUID, bool]:
    recovered = recovered or is_late_webhook(event.timestamp)
    user_id = account.user_id
    if contact_id is None:
        contact_id = upsert_whatsapp_contact(
            db, user_id=user_id, whatsapp_id=event.sender, profile_name=profile_name
        )
    conversation_id, created = get_or_create_conversation(
        db, user_id=user_id, account_id=account.id, contact_id=contact_id
    )
    reply_id = event.context.id if event.context else None
    reply_to_id = None
    metadata = dict(transport_metadata or {})
    if recovered:
        metadata["history_recovered"] = True
    if reply_id and reply_id != event.id:
        metadata["reply_to_whatsapp_message_id"] = reply_id
        reply_to_id = find_reply_target(
            db, user_id=user_id, conversation_id=conversation_id, whatsapp_message_id=reply_id
        )

    media = event.media
    message_type = event.type
    content = event.text.body if event.text is not None else None
    if media is not None:
        content = media.caption
        media_metadata = media.model_dump(
            include={"sha256", "voice", "animated"}, exclude_none=True
        )
        if media_metadata:
            metadata["media"] = media_metadata
        if event.type == "sticker":
            message_type = "image"
            metadata["provider_type"] = "sticker"

    message_id = insert_incoming_message(
        db,
        Message(
            user_id=user_id,
            conversation_id=conversation_id,
            whatsapp_message_id=event.id,
            message_type=message_type,
            content=content,
            reply_to_id=reply_to_id,
            message_timestamp=event.timestamp,
            provider_metadata=metadata or None,
        ),
    )
    if message_id is None:
        raise DuplicateIncomingMessage
    if media is not None:
        db.add(
            MessageAttachment(
                user_id=user_id,
                message_id=message_id,
                media_id=media.id,
                media_type=event.type,
                mime_type=media.mime_type,
                filename=media.filename,
                download_after=(
                    datetime.now(UTC) if event.type in SUPPORTED_MEDIA_TYPES
                    and (not isinstance(event, NormalizedInbound) or media.sha256) else None
                ),
            )
        )
    link_waiting_replies(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        whatsapp_message_id=event.id,
    )
    record_incoming_activity(
        db, user_id=user_id, conversation_id=conversation_id, timestamp=event.timestamp
    )
    if recovered:
        return conversation_id, message_id, created
    if message_type == "text" and analyzable_text(content):
        enqueue_intelligence(
            db, user_id=user_id, conversation_id=conversation_id, message_id=message_id
        )
    if (message_type == "audio" and media is not None and media.voice is True) or (
        message_type == "text" and content and content.strip()
    ):
        enqueue_preparation(db, user_id, conversation_id)
    return conversation_id, message_id, created
