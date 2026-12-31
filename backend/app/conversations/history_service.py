from collections import defaultdict
from uuid import UUID

from sqlalchemy.orm import Session

from app.assistance.schemas import AssistanceDetails
from app.conversations.pagination import InvalidCursor, cursor_scope, decode_cursor, encode_cursor
from app.conversations.queries import (
    ConversationRow,
    clear_unread_if_version_matches,
    conversation_exists,
    get_conversation_summary,
    list_attachments_for_messages,
    list_conversation_summaries,
    list_messages,
    list_reply_previews,
)
from app.conversations.schemas import (
    AttachmentMetadata,
    ContactDetails,
    ConversationDetails,
    ConversationFilters,
    HistoryMessage,
    HistoryPage,
    HistoryPagination,
    MessagePreview,
)
from app.conversations.service import ConversationNotFound
from app.labels.schemas import LabelDetails
from app.labels.service import HUMAN_ASSISTANCE
from app.realtime.schemas import ConversationEvent, ConversationEventData
from app.realtime.service import event_transaction
from app.transcription.queries import list_attachment_transcriptions
from app.transcription.schemas import AttachmentTranscription
from app.whatsapp.schemas import WhatsAppAccountDetails


class StaleReadVersion(Exception):
    pass


def _details(row: ConversationRow) -> ConversationDetails:
    conversation, contact, account, preview, labels, assistance = row
    details = AssistanceDetails.model_validate(assistance) if assistance else None
    summaries = [LabelDetails.model_validate(label) for label in labels or ()]
    if details and details.status == "active":
        summaries.insert(0, HUMAN_ASSISTANCE)
    return ConversationDetails(
        id=conversation.id,
        status=conversation.status,
        unread_count=conversation.unread_count,
        read_version=conversation.read_version,
        last_message_at=conversation.last_message_at,
        contact=ContactDetails.model_validate(contact),
        whatsapp_account=WhatsAppAccountDetails.model_validate(account),
        last_message=MessagePreview.model_validate(preview) if preview is not None else None,
        labels=summaries,
        assistance=details,
    )


def get_conversation_history(
    db: Session, *, user_id: UUID, filters: ConversationFilters
) -> HistoryPage[ConversationDetails]:
    scope_parts: tuple[str | UUID | bool | None, ...] = (
        "conversations",
        user_id,
        filters.account_id,
        filters.unread,
        filters.search,
    )
    if filters.label_id is not None:
        scope_parts = (*scope_parts, filters.label_id)
    scope = cursor_scope(*scope_parts)
    before = None
    if filters.cursor is not None:
        position = decode_cursor(filters.cursor, scope)
        before = position.timestamp, position.id
    rows = list_conversation_summaries(
        db,
        user_id=user_id,
        account_id=filters.account_id,
        unread=filters.unread,
        search=filters.search,
        before=before,
        limit=filters.limit,
        label_id=filters.label_id,
    )
    items = [_details(row) for row in rows[: filters.limit]]
    has_more = len(rows) > filters.limit
    next_cursor = (
        encode_cursor(scope, items[-1].last_message_at, items[-1].id) if has_more else None
    )
    return HistoryPage(items=items, next_cursor=next_cursor, has_more=has_more)


def get_conversation(db: Session, *, user_id: UUID, conversation_id: UUID) -> ConversationDetails:
    row = get_conversation_summary(db, user_id=user_id, conversation_id=conversation_id)
    if row is None:
        raise ConversationNotFound
    return _details(row)


def get_message_history(
    db: Session, *, user_id: UUID, conversation_id: UUID, pagination: HistoryPagination
) -> HistoryPage[HistoryMessage]:
    owner = {"user_id": user_id, "conversation_id": conversation_id}
    if not conversation_exists(db, **owner):
        raise ConversationNotFound

    scope = cursor_scope("messages", user_id, conversation_id)
    before = None
    if pagination.cursor is not None:
        position = decode_cursor(pagination.cursor, scope)
        if position.timestamp is None:
            raise InvalidCursor
        before = position.timestamp, position.id
    rows = list_messages(db, **owner, before=before, limit=pagination.limit, lookahead=True)
    page_rows = rows[: pagination.limit]
    attachments: dict[UUID, list[AttachmentMetadata]] = defaultdict(list)
    if page_rows:
        stored_attachments = list_attachments_for_messages(
            db, user_id=user_id, message_ids=[message.id for message in page_rows]
        )
        audio_ids = [
            attachment.id for attachment in stored_attachments if attachment.media_type == "audio"
        ]
        transcriptions: dict[UUID, AttachmentTranscription] = {}
        if audio_ids:
            for job in list_attachment_transcriptions(
                db, user_id=user_id, attachment_ids=audio_ids
            ):
                transcriptions[job.attachment_id] = AttachmentTranscription.model_validate(job)
        for attachment in stored_attachments:
            state = "unavailable"
            if attachment.storage_path == attachment.id.hex:
                state = "available"
            elif attachment.download_after is not None:
                state = "pending"
            attachments[attachment.message_id].append(
                AttachmentMetadata.model_validate(attachment).model_copy(
                    update={
                        "availability": state,
                        "transcription": transcriptions.get(attachment.id),
                    }
                )
            )

    replies: dict[UUID, MessagePreview] = {}
    reply_ids = {message.reply_to_id for message in page_rows if message.reply_to_id is not None}
    if reply_ids:
        for reply_id, direction, message_type, preview, timestamp in list_reply_previews(
            db, **owner, message_ids=reply_ids
        ):
            replies[reply_id] = MessagePreview(
                id=reply_id,
                direction=direction,
                message_type=message_type,
                preview=preview,
                message_timestamp=timestamp,
            )
    items = [
        HistoryMessage(
            id=message.id,
            whatsapp_message_id=message.whatsapp_message_id,
            idempotency_key=message.idempotency_key if message.direction == "outbound" else None,
            direction=message.direction,
            message_type=message.message_type,
            content=message.content,
            status=message.status,
            message_timestamp=message.message_timestamp,
            reply_to_id=message.reply_to_id,
            reply_to=replies.get(message.reply_to_id) if message.reply_to_id is not None else None,
            attachments=attachments[message.id],
        )
        for message in page_rows
    ]
    has_more = len(rows) > pagination.limit
    next_cursor = (
        encode_cursor(scope, items[-1].message_timestamp, items[-1].id) if has_more else None
    )
    return HistoryPage(items=items, next_cursor=next_cursor, has_more=has_more)


def mark_conversation_read(
    db: Session, *, user_id: UUID, conversation_id: UUID, read_version: int
) -> None:
    owner = {"user_id": user_id, "conversation_id": conversation_id}
    with event_transaction(db) as events:
        if clear_unread_if_version_matches(db, **owner, read_version=read_version):
            events.append(
                (
                    user_id,
                    ConversationEvent(
                        type="conversation.read",
                        data=ConversationEventData(conversation_id=conversation_id),
                    ),
                )
            )
            return
        if not conversation_exists(db, **owner):
            raise ConversationNotFound
        raise StaleReadVersion
