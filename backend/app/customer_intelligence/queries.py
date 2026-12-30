from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.conversations.models import Conversation, Message
from app.customer_intelligence.models import IntelligenceEntry
from app.transcription.models import MessageTranscription


def load_entries(
    db: Session, *, user_id: UUID, conversation_id: UUID, for_update: bool = False
) -> Sequence[IntelligenceEntry]:
    """Serialize writers on the existing parent, including the first delivery."""
    owner = select(Conversation.id).where(
        Conversation.user_id == user_id, Conversation.id == conversation_id
    )
    if for_update:
        owner = owner.with_for_update(key_share=True)  # Serialize ledger writers, allow FK checks.
    if db.scalar(owner) is None:
        raise LookupError("Conversation not found.")
    return db.scalars(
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
    ).all()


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
