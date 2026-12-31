from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, defer, joinedload, selectinload

from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.customer_intelligence.models import IntelligenceEntry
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
        select(IntelligenceEntry)
        .where(
            IntelligenceEntry.user_id == user_id,
            IntelligenceEntry.conversation_id == conversation_id,
        )
        .order_by(IntelligenceEntry.position)
        .options(
            selectinload(IntelligenceEntry.operations),
            joinedload(IntelligenceEntry.inbox).load_only(
                Message.message_timestamp, Message.direction, Message.status
            ),
        )
    )
    if not include_audit:
        statement = statement.options(defer(IntelligenceEntry.reference_audit, raiseload=True))
    return db.scalars(statement).all()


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
