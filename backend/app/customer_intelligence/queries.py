from collections.abc import Sequence
from datetime import datetime
from itertools import groupby
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.orm import Session, defer, joinedload, selectinload

from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.customer_intelligence.models import IntelligenceEntry, IntelligenceOperation
from app.transcription.models import MessageTranscription

FICHE_CHANNEL = "bi3li_fiche"


def notify_fiche(db: Session, user_id: UUID, conversation_id: UUID, revision: int) -> None:
    db.execute(select(func.pg_notify(FICHE_CHANNEL, f"{user_id}:{conversation_id}:{revision}")))


def load_entries(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    for_update: bool = False,
    include_audit: bool = True,
) -> Sequence[IntelligenceEntry]:
    """Serialize writers on the existing parent, including the first delivery."""
    owner = select(Conversation.id).where(
        Conversation.user_id == user_id, Conversation.id == conversation_id
    )
    if for_update:
        owner = owner.with_for_update(key_share=True)  # Serialize ledger writers, allow FK checks.
    if db.scalar(owner) is None:
        raise LookupError("Conversation not found.")
    statement = (
        _ledger_entries(user_id, include_audit=include_audit)
        .where(IntelligenceEntry.conversation_id == conversation_id)
        .options(selectinload(IntelligenceEntry.operations))
    )
    return db.scalars(statement).all()


def _ledger_entries(user_id: UUID, *, include_audit: bool) -> Select[tuple[IntelligenceEntry]]:
    statement = (
        select(IntelligenceEntry)
        .where(IntelligenceEntry.user_id == user_id)
        .order_by(IntelligenceEntry.conversation_id, IntelligenceEntry.position)
        .options(
            joinedload(IntelligenceEntry.inbox).load_only(
                Message.message_timestamp, Message.direction, Message.status
            ),
        )
    )
    if not include_audit:
        statement = statement.options(defer(IntelligenceEntry.reference_audit, raiseload=True))
    return statement


class FicheSourceRow(NamedTuple):
    id: UUID
    message_timestamp: datetime
    direction: str
    status: str


class FicheOperationRow(NamedTuple):
    ordinal: int
    operation_key: str
    payload: dict


class FicheLedgerRow(NamedTuple):
    user_id: UUID
    conversation_id: UUID
    position: int
    created_at: datetime
    manual_edit: dict | None
    manual_request_id: UUID | None
    manual_city: str | None
    operation_count: int
    issues: list[str]
    source_message_id: str | None
    source_part: str | None
    revision: int | None
    speaker: str | None
    source_text: str | None
    reply_to: str | None
    inbox: FicheSourceRow | None
    operations: list[FicheOperationRow]
    reference_audit: None = None


def load_fiche_entries(
    db: Session, *, user_id: UUID, conversation_ids: Sequence[UUID]
) -> Sequence[FicheLedgerRow]:
    """Batch the immutable ledger input without ORM hydration or private audit columns."""
    entry, operation = IntelligenceEntry, IntelligenceOperation
    statement = (
        select(
            entry.user_id, entry.conversation_id, entry.position, entry.created_at,
            entry.manual_edit, entry.manual_request_id, entry.manual_city, entry.operation_count,
            entry.issues, entry.source_message_id, entry.source_part, entry.revision, entry.speaker,
            entry.source_text, entry.reply_to, Message.id.label("inbox_id"),
            Message.message_timestamp, Message.direction, Message.status,
            operation.ordinal, operation.operation_key, operation.payload,
        )
        .outerjoin(Message, and_(
            Message.user_id == entry.user_id, Message.conversation_id == entry.conversation_id,
            Message.id == entry.message_id,
        ))
        .outerjoin(operation, and_(
            operation.user_id == entry.user_id, operation.conversation_id == entry.conversation_id,
            operation.position == entry.position,
        ))
        .where(entry.user_id == user_id, entry.conversation_id.in_(conversation_ids))
        .order_by(entry.conversation_id, entry.position, operation.ordinal)
    )
    result = []
    for _, group in groupby(
        db.execute(statement), key=lambda row: (row.conversation_id, row.position),
    ):
        rows = list(group)
        row = rows[0]
        inbox = FicheSourceRow(
            row.inbox_id, row.message_timestamp, row.direction, row.status,
        ) if row.inbox_id is not None else None
        operations = [
            FicheOperationRow(item.ordinal, item.operation_key, item.payload)
            for item in rows if item.ordinal is not None
        ]
        result.append(FicheLedgerRow(
            row.user_id, row.conversation_id, row.position, row.created_at,
            row.manual_edit, row.manual_request_id, row.manual_city, row.operation_count, row.issues,
            row.source_message_id, row.source_part, row.revision, row.speaker, row.source_text,
            row.reply_to, inbox, operations,
        ))
    return result


def fiche_identity(
    db: Session, *, user_id: UUID, conversation_id: UUID
) -> tuple[Conversation, Contact]:
    row = db.execute(
        select(Conversation, Contact)
        .join(Contact, and_(Contact.id == Conversation.contact_id, Contact.user_id == user_id))
        .where(Conversation.id == conversation_id, Conversation.user_id == user_id)
    ).one_or_none()
    if row is None:
        raise LookupError("Conversation not found.")
    conversation, contact = row
    return conversation, contact


def lock_message(db: Session, *, user_id: UUID, conversation_id: UUID, message_id: UUID) -> Message:
    message = db.scalar(
        select(Message)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.id == message_id,
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if message is None:
        raise LookupError("Message not found.")
    return message


def lock_transcript(db: Session, *, user_id: UUID, message_id: UUID) -> str:
    texts = db.scalars(
        select(MessageTranscription.transcription_text)
        .where(
            MessageTranscription.user_id == user_id,
            MessageTranscription.message_id == message_id,
            MessageTranscription.status == "completed",
        )
        .limit(2)
        .with_for_update(read=True)
    ).all()
    if len(texts) != 1 or not texts[0]:
        raise ValueError("Expected a single completed transcript.")
    return texts[0]
