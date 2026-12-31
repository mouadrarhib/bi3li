from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select, true, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, aliased

from app.assistance.models import ConversationAssistance
from app.assistance.queries import active_assistance, assistance_summary
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment, MessageStatus
from app.labels.queries import has_contact_label, summarize_contact_labels
from app.labels.schemas import HUMAN_ASSISTANCE_ID, LabelID
from app.whatsapp.models import WhatsAppAccount

CUSTOMER_SERVICE_WINDOW = timedelta(hours=24)


def get_or_create_conversation(
    db: Session, *, user_id: UUID, account_id: UUID, contact_id: UUID
) -> tuple[UUID, bool]:
    conversation_id = db.scalar(
        insert(Conversation)
        .values(user_id=user_id, whatsapp_account_id=account_id, contact_id=contact_id)
        .on_conflict_do_nothing(constraint="uq_conversations_account_contact")
        .returning(Conversation.id)
    )
    if conversation_id is not None:
        return conversation_id, True
    conversation_id = db.execute(
        select(Conversation.id).where(
            Conversation.user_id == user_id,
            Conversation.whatsapp_account_id == account_id,
            Conversation.contact_id == contact_id,
        )
    ).scalar_one()
    return conversation_id, False


def find_reply_target(
    db: Session, *, user_id: UUID, conversation_id: UUID, whatsapp_message_id: str
) -> UUID | None:
    return db.scalar(
        select(Message.id).where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.whatsapp_message_id == whatsapp_message_id,
        )
    )


def insert_incoming_message(db: Session, message: Message) -> UUID | None:
    return insert_provider_message(db, message, direction="inbound", status="received")


def insert_provider_message(
    db: Session, message: Message, *, direction: str, status: str
) -> UUID | None:
    return db.scalar(
        insert(Message)
        .values(
            user_id=message.user_id,
            conversation_id=message.conversation_id,
            whatsapp_message_id=message.whatsapp_message_id,
            direction=direction,
            message_type=message.message_type,
            content=message.content,
            reply_to_id=message.reply_to_id,
            status=status,
            message_timestamp=message.message_timestamp,
            provider_metadata=message.provider_metadata,
        )
        .on_conflict_do_nothing(constraint="uq_messages_whatsapp_message_id")
        .returning(Message.id)
    )


def link_waiting_replies(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    whatsapp_message_id: str,
) -> None:
    db.execute(
        update(Message)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.id != message_id,
            Message.reply_to_id.is_(None),
            Message.provider_metadata["reply_to_whatsapp_message_id"].astext == whatsapp_message_id,
        )
        .values(reply_to_id=message_id)
    )


def record_incoming_activity(
    db: Session, *, user_id: UUID, conversation_id: UUID, timestamp: datetime
) -> None:
    db.execute(
        update(Conversation)
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        .values(
            unread_count=Conversation.unread_count + 1,
            read_version=Conversation.read_version + 1,
            last_message_at=func.greatest(Conversation.last_message_at, timestamp),
        )
    )


def get_outgoing_target(
    db: Session, *, user_id: UUID, conversation_id: UUID
) -> tuple[WhatsAppAccount, Contact] | None:
    return (
        db.execute(
            select(WhatsAppAccount, Contact)
            .select_from(Conversation)
            .join(
                WhatsAppAccount,
                and_(
                    WhatsAppAccount.id == Conversation.whatsapp_account_id,
                    WhatsAppAccount.user_id == Conversation.user_id,
                ),
            )
            .join(
                Contact,
                and_(
                    Contact.id == Conversation.contact_id,
                    Contact.user_id == Conversation.user_id,
                ),
            )
            .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        )
        .tuples()
        .one_or_none()
    )


def lock_inbound_version(db: Session, *, user_id: UUID, conversation_id: UUID) -> int | None:
    return db.scalar(
        select(Conversation.read_version)
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        .with_for_update(key_share=True)  # FOR NO KEY UPDATE; serializes with inbound activity.
    )


def latest_inbound_at(db: Session, *, user_id: UUID, conversation_id: UUID) -> datetime | None:
    return db.scalar(
        select(Message.message_timestamp)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.direction == "inbound",
        )
        .order_by(Message.message_timestamp.desc())
        .limit(1)
    )


def get_outgoing_by_key(
    db: Session, *, user_id: UUID, conversation_id: UUID, key: UUID
) -> Message | None:
    return db.scalar(
        select(Message).where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.direction == "outbound",
            Message.idempotency_key == key,
        )
    )


def insert_pending_message(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    key: UUID,
    content: str | None,
    timestamp: datetime,
    message_type: str = "text",
    provider_metadata: dict[str, object] | None = None,
    automatic_send_id: UUID | None = None,
) -> Message | None:
    return db.scalar(
        insert(Message)
        .values(
            user_id=user_id,
            conversation_id=conversation_id,
            idempotency_key=key,
            direction="outbound",
            message_type=message_type,
            content=content,
            provider_metadata=provider_metadata,
            automatic_send_id=automatic_send_id,
            status="pending",
            message_timestamp=timestamp,
        )
        .on_conflict_do_nothing(constraint="uq_messages_owner_conversation_idempotency")
        .returning(Message)
    )


def lock_outgoing_message(
    db: Session, *, user_id: UUID, conversation_id: UUID, message_id: UUID
) -> Message:
    return db.execute(
        select(Message)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.id == message_id,
            Message.direction == "outbound",
        )
        .with_for_update(of=Message)
    ).scalar_one()


def lock_outgoing_for_delivery(
    db: Session,
    *,
    user_id: UUID,
    account_id: UUID,
    provider_id: str,
    callback_id: UUID | None,
    recipient_id: str | None,
) -> Message | None:
    statement = (
        select(Message)
        .join(
            Conversation,
            and_(
                Conversation.id == Message.conversation_id,
                Conversation.user_id == Message.user_id,
            ),
        )
        .where(
            Message.user_id == user_id,
            Conversation.whatsapp_account_id == account_id,
            Message.direction == "outbound",
        )
    )
    if callback_id is None:
        statement = statement.where(Message.whatsapp_message_id == provider_id)
    else:
        statement = statement.where(
            Message.id == callback_id,
            or_(Message.whatsapp_message_id == provider_id, Message.whatsapp_message_id.is_(None)),
        )
    if recipient_id is not None:
        statement = statement.join(
            Contact,
            and_(
                Contact.id == Conversation.contact_id,
                Contact.user_id == Conversation.user_id,
            ),
        ).where(Contact.whatsapp_id == recipient_id)
    return db.scalar(statement.with_for_update(of=Message))


def outgoing_status_exists(
    db: Session, *, user_id: UUID, message_id: UUID, status: str, timestamp: datetime
) -> bool:
    return (
        db.scalar(
            select(MessageStatus.id)
            .where(
                MessageStatus.user_id == user_id,
                MessageStatus.message_id == message_id,
                MessageStatus.status == status,
                MessageStatus.event_timestamp == timestamp,
            )
            .limit(1)
        )
        is not None
    )


def record_outgoing_activity(
    db: Session, *, user_id: UUID, conversation_id: UUID, timestamp: datetime
) -> None:
    db.execute(
        update(Conversation)
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        .values(last_message_at=func.greatest(Conversation.last_message_at, timestamp))
    )


def list_messages(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    before: tuple[datetime, UUID] | None = None,
    limit: int = 50,
    lookahead: bool = False,
) -> Sequence[Message]:
    if not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100.")

    statement = select(Message).where(
        Message.user_id == user_id, Message.conversation_id == conversation_id
    )
    if before is not None:
        timestamp, message_id = before
        if timestamp.utcoffset() is None:
            raise ValueError("Cursor timestamp must be timezone-aware.")
        statement = statement.where(
            tuple_(Message.message_timestamp, Message.id) < (timestamp, message_id)
        )

    return db.scalars(
        statement.order_by(Message.message_timestamp.desc(), Message.id.desc()).limit(
            limit + int(lookahead)
        )
    ).all()


ConversationRow = tuple[
    Conversation,
    Contact,
    WhatsAppAccount,
    dict[str, object] | None,
    list[dict[str, object]] | None,
    dict[str, object] | None,
]


def _conversation_summaries(
    selection: Select[tuple[Conversation]],
) -> Select[ConversationRow]:
    selected = selection.cte("selected_conversations")
    conversation = aliased(Conversation, selected)
    labels = summarize_contact_labels(select(selected.c.user_id, selected.c.contact_id))
    latest = (
        select(
            func.jsonb_build_object(
                "id",
                Message.id,
                "direction",
                Message.direction,
                "message_type",
                Message.message_type,
                "preview",
                func.left(Message.content, 160),
                "message_timestamp",
                Message.message_timestamp,
                type_=JSONB,
            ).label("preview")
        )
        .where(
            Message.user_id == conversation.user_id,
            Message.conversation_id == conversation.id,
        )
        .order_by(Message.message_timestamp.desc(), Message.id.desc())
        .limit(1)
        .correlate(conversation)
        .lateral("latest_message")
    )
    return (
        select(
            conversation,
            Contact,
            WhatsAppAccount,
            latest.c.preview,
            labels.c.labels,
            assistance_summary(),
        )
        .select_from(conversation)
        .join(
            Contact,
            and_(
                Contact.user_id == conversation.user_id,
                Contact.id == conversation.contact_id,
            ),
        )
        .join(
            WhatsAppAccount,
            and_(
                WhatsAppAccount.user_id == conversation.user_id,
                WhatsAppAccount.id == conversation.whatsapp_account_id,
            ),
        )
        .outerjoin(latest, true())
        .outerjoin(
            labels,
            and_(
                labels.c.user_id == conversation.user_id,
                labels.c.contact_id == conversation.contact_id,
            ),
        )
        .outerjoin(
            ConversationAssistance,
            and_(
                ConversationAssistance.user_id == conversation.user_id,
                ConversationAssistance.conversation_id == conversation.id,
            ),
        )
        .order_by(conversation.last_message_at.desc().nulls_last(), conversation.id.desc())
    )


def list_conversation_summaries(
    db: Session,
    *,
    user_id: UUID,
    account_id: UUID | None,
    unread: bool | None,
    search: str | None,
    before: tuple[datetime | None, UUID] | None,
    limit: int,
    label_id: LabelID | None = None,
) -> Sequence[ConversationRow]:
    statement = select(Conversation).where(Conversation.user_id == user_id)
    if account_id is not None:
        statement = statement.where(Conversation.whatsapp_account_id == account_id)
    if unread is not None:
        statement = statement.where(
            Conversation.unread_count > 0 if unread else Conversation.unread_count == 0
        )
    if label_id == HUMAN_ASSISTANCE_ID:
        statement = statement.where(active_assistance())
    elif isinstance(label_id, UUID):
        statement = statement.where(has_contact_label(label_id))
    if search:
        matching_contact = select(Contact.id).where(
            Contact.user_id == Conversation.user_id,
            Contact.id == Conversation.contact_id,
            or_(
                Contact.profile_name.icontains(search, autoescape=True),
                Contact.phone_number.icontains(search, autoescape=True),
            ),
        )
        statement = statement.where(matching_contact.exists())
    if before is not None:
        timestamp, conversation_id = before
        if timestamp is None:
            statement = statement.where(
                Conversation.last_message_at.is_(None), Conversation.id < conversation_id
            )
        else:
            statement = statement.where(
                or_(
                    tuple_(Conversation.last_message_at, Conversation.id)
                    < (timestamp, conversation_id),
                    Conversation.last_message_at.is_(None),
                )
            )
    statement = statement.order_by(
        Conversation.last_message_at.desc().nulls_last(), Conversation.id.desc()
    ).limit(limit + 1)
    return db.execute(_conversation_summaries(statement)).tuples().all()


def get_conversation_summary(
    db: Session, *, user_id: UUID, conversation_id: UUID
) -> ConversationRow | None:
    statement = select(Conversation).where(
        Conversation.user_id == user_id, Conversation.id == conversation_id
    )
    return db.execute(_conversation_summaries(statement)).tuples().one_or_none()


def conversation_exists(db: Session, *, user_id: UUID, conversation_id: UUID) -> bool:
    return (
        db.scalar(
            select(Conversation.id).where(
                Conversation.user_id == user_id, Conversation.id == conversation_id
            )
        )
        is not None
    )


def list_reply_previews(
    db: Session, *, user_id: UUID, conversation_id: UUID, message_ids: set[UUID]
) -> Sequence[tuple[UUID, str, str, str | None, datetime]]:
    return (
        db.execute(
            select(
                Message.id,
                Message.direction,
                Message.message_type,
                func.left(Message.content, 160),
                Message.message_timestamp,
            ).where(
                Message.user_id == user_id,
                Message.conversation_id == conversation_id,
                Message.id.in_(message_ids),
            )
        )
        .tuples()
        .all()
    )


def list_attachments_for_messages(
    db: Session, *, user_id: UUID, message_ids: Sequence[UUID]
) -> Sequence[MessageAttachment]:
    return db.scalars(
        select(MessageAttachment)
        .where(
            MessageAttachment.user_id == user_id,
            MessageAttachment.message_id.in_(message_ids),
        )
        .order_by(MessageAttachment.message_id, MessageAttachment.id)
    ).all()


def clear_unread_if_version_matches(
    db: Session, *, user_id: UUID, conversation_id: UUID, read_version: int
) -> bool:
    return (
        db.scalar(
            update(Conversation)
            .where(
                Conversation.user_id == user_id,
                Conversation.id == conversation_id,
                Conversation.read_version == read_version,
            )
            .values(unread_count=0)
            .returning(Conversation.id)
        )
        is not None
    )


def list_message_statuses(
    db: Session, *, user_id: UUID, message_id: UUID
) -> Sequence[MessageStatus]:
    return db.scalars(
        select(MessageStatus)
        .where(MessageStatus.user_id == user_id, MessageStatus.message_id == message_id)
        .order_by(MessageStatus.event_timestamp, MessageStatus.id)
    ).all()
