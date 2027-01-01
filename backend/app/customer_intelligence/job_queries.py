from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.auth.models import User
from app.conversations.models import Message
from app.customer_intelligence.models import IntelligenceEntry, IntelligenceJob


def analyzable_text(text: str | None) -> bool:
    # Match the extractor's input boundary. Empty captions and media are not evidence here.
    return bool(text and len(text) <= 8192 and "\x00" not in text and text.strip())


def enqueue_intelligence(
    db: Session, *, user_id: UUID, conversation_id: UUID, message_id: UUID,
    transcript: str | None = None,
) -> None:
    if not db.scalar(select(Message.id).where(
        Message.id == message_id, Message.user_id == user_id,
        Message.conversation_id == conversation_id, ~Message.is_historical,
    )):
        return
    fingerprint = sha256(transcript.encode()).hexdigest() if transcript is not None else None
    statement = insert(IntelligenceJob).values(
        message_id=message_id, user_id=user_id, conversation_id=conversation_id,
        transcript_hash=fingerprint, available_at=func.clock_timestamp(),
    )
    if fingerprint is None:
        statement = statement.on_conflict_do_nothing(index_elements=[IntelligenceJob.message_id])
    else:
        statement = statement.on_conflict_do_update(
            index_elements=[IntelligenceJob.message_id],
            set_={
                "transcript_hash": fingerprint,
                "available_at": func.clock_timestamp(),
                "queued_at": func.clock_timestamp(),
                "claim_token": None,
                "attempts": 0,
                "last_error": None,
            },
            where=IntelligenceJob.transcript_hash.is_distinct_from(fingerprint),
        )
    db.execute(statement)


def lock_due_intelligence(db: Session) -> IntelligenceJob | None:
    earlier_job = aliased(IntelligenceJob)
    earlier_message = aliased(Message)
    # Only claim a conversation's oldest queued message, even when another
    # worker holds its lease. Context for later turns can depend on that receipt.
    earlier_pending = (
        select(1)
        .select_from(earlier_job)
        .join(earlier_message, earlier_message.id == earlier_job.message_id)
        .where(
            earlier_job.conversation_id == IntelligenceJob.conversation_id,
            earlier_job.available_at.is_not(None),
            tuple_(earlier_message.message_timestamp, earlier_job.message_id)
            < tuple_(Message.message_timestamp, IntelligenceJob.message_id),
        )
        .exists()
    )
    return db.scalar(
        select(IntelligenceJob)
        .join(User, User.id == IntelligenceJob.user_id)
        .join(Message, Message.id == IntelligenceJob.message_id)
        .where(
            User.is_active, IntelligenceJob.available_at <= func.clock_timestamp(), ~earlier_pending,
        )
        .order_by(IntelligenceJob.available_at, IntelligenceJob.message_id)
        .limit(1)
        .with_for_update(of=IntelligenceJob, skip_locked=True)
    )


def lock_intelligence_claim(db: Session, message_id: UUID, token: UUID) -> IntelligenceJob | None:
    return db.scalar(
        select(IntelligenceJob)
        .where(IntelligenceJob.message_id == message_id, IntelligenceJob.claim_token == token)
        .with_for_update()
    )


def job_receipt(db: Session, job: IntelligenceJob) -> IntelligenceEntry | None:
    receipt = db.scalar(
        select(IntelligenceEntry)
        .where(
            IntelligenceEntry.user_id == job.user_id,
            IntelligenceEntry.conversation_id == job.conversation_id,
            IntelligenceEntry.message_id == job.message_id,
            IntelligenceEntry.source_part == (
                "voice_transcript" if job.transcript_hash is not None else "text"
            ),
        )
        .order_by(IntelligenceEntry.position.desc())
        .limit(1)
    )
    if receipt is None or receipt.source_text is None or (
        job.transcript_hash is not None
        and sha256(receipt.source_text.encode()).hexdigest() != job.transcript_hash
    ):
        return None
    return receipt
