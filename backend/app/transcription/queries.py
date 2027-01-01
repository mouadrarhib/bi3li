from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.conversations.models import Message, MessageAttachment
from app.customer_intelligence.job_queries import analyzable_text, enqueue_intelligence
from app.reply_suggestions.queries import enqueue_preparation, owns_unanswered_message
from app.transcription import FIHRIA_MODEL_NAME
from app.transcription.models import MessageTranscription, TranscriptionStatus
from app.transcription.schemas import TranscriptionResult

NOTIFICATION_CHANNEL = "bi3li_transcription"


def enqueue_transcription(db: Session, attachment: MessageAttachment) -> None:
    db.execute(
        insert(MessageTranscription)
        .values(
            user_id=attachment.user_id,
            message_id=attachment.message_id,
            attachment_id=attachment.id,
            model_name=FIHRIA_MODEL_NAME,
        )
        .on_conflict_do_nothing(constraint="uq_message_transcriptions_attachment")
    )


def lock_due_transcription(db: Session, *, now: datetime) -> MessageTranscription | None:
    return db.scalar(
        select(MessageTranscription)
        .where(MessageTranscription.available_at <= now)
        .order_by(MessageTranscription.available_at, MessageTranscription.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def lock_transcription_claim(
    db: Session, *, transcription_id: UUID, user_id: UUID, claim_token: UUID
) -> MessageTranscription | None:
    return db.scalar(
        select(MessageTranscription)
        .where(
            MessageTranscription.id == transcription_id,
            MessageTranscription.user_id == user_id,
            MessageTranscription.status == "processing",
            MessageTranscription.claim_token == claim_token,
        )
        .with_for_update()
    )


def list_attachment_transcriptions(
    db: Session, *, user_id: UUID, attachment_ids: Sequence[UUID]
) -> Sequence[MessageTranscription]:
    return db.scalars(
        select(MessageTranscription).where(
            MessageTranscription.user_id == user_id,
            MessageTranscription.attachment_id.in_(attachment_ids),
        )
    ).all()


def notify_terminal_transcription(db: Session, transcription_id: UUID) -> None:
    # PostgreSQL delivers NOTIFY only if the transaction commits.
    db.execute(select(func.pg_notify(NOTIFICATION_CHANNEL, str(transcription_id))))


def schedule_completed_transcript(db: Session, job: MessageTranscription) -> None:
    conversation_id = db.scalar(
        select(Message.conversation_id).where(
            Message.user_id == job.user_id,
            Message.id == job.message_id,
            Message.direction == "inbound",
            ~Message.is_historical,
        )
    )
    if conversation_id is not None and analyzable_text(job.transcription_text):
        enqueue_intelligence(
            db, user_id=job.user_id, conversation_id=conversation_id,
            message_id=job.message_id, transcript=job.transcription_text,
        )
    if conversation_id is not None and owns_unanswered_message(
        db,
        job.user_id,
        conversation_id,
        job.message_id,
    ):
        enqueue_preparation(db, job.user_id, conversation_id)


def save_manual_transcript(
    db: Session, *, user_id: UUID, attachment_id: UUID, result: TranscriptionResult
) -> None:
    """Store a manually completed inbound transcript just like a worker result."""
    message_id = db.scalar(
        select(Message.id)
        .join(
            MessageAttachment,
            (MessageAttachment.user_id == Message.user_id)
            & (MessageAttachment.message_id == Message.id),
        )
        .where(
            Message.user_id == user_id, MessageAttachment.id == attachment_id,
            Message.direction == "inbound", Message.message_type == "audio",
        )
    )
    if message_id is None:
        return
    result_values = {
        "status": "completed",
        "transcription_text": result.text,
        "detected_language": result.language,
        "processing_duration": result.processing_duration_seconds,
        "available_at": None,
        "claim_token": None,
        "error_message": None,
        "retry_count": 0,
    }
    job = db.scalars(
        insert(MessageTranscription)
        .values(
            user_id=user_id, message_id=message_id, attachment_id=attachment_id,
            model_name=FIHRIA_MODEL_NAME, **result_values,
        )
        .on_conflict_do_update(
            constraint="uq_message_transcriptions_attachment",
            set_=dict(**result_values, updated_at=func.clock_timestamp()),
            where=(MessageTranscription.status != "completed")
            | MessageTranscription.transcription_text.is_distinct_from(result.text),
        )
        .returning(MessageTranscription)
    ).one_or_none()
    if job is not None:
        schedule_completed_transcript(db, job)
        notify_terminal_transcription(db, job.id)


def get_terminal_transcription(
    db: Session, transcription_id: UUID
) -> tuple[UUID, UUID, UUID, UUID, TranscriptionStatus] | None:
    statement = (
        select(
            MessageTranscription.user_id,
            Message.conversation_id,
            MessageTranscription.message_id,
            MessageTranscription.attachment_id,
            MessageTranscription.status,
        )
        .join(
            Message,
            (Message.user_id == MessageTranscription.user_id)
            & (Message.id == MessageTranscription.message_id),
        )
        .where(
            MessageTranscription.id == transcription_id,
            MessageTranscription.status.in_(("completed", "failed")),
        )
    )
    return db.execute(statement).tuples().one_or_none()
