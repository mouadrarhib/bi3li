from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Row, and_, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.auth.models import User
from app.conversations.models import Conversation, Message, MessageAttachment
from app.reply_suggestions.models import ReplyPreparation
from app.resource_recommendations.queries import MAX_CUSTOMER_CHARS
from app.transcription.models import MessageTranscription

NOTIFICATION_CHANNEL = "bi3li_reply_preparation"
DEBOUNCE = timedelta(seconds=3)
BURST_LIMIT = 32
BURST_BYTE_LIMIT = 16 * 1024


@dataclass(frozen=True)
class CustomerBurst:
    latest_id: UUID | None
    readable_ids: tuple[UUID, ...] = ()
    waiting: bool = False
    missing_audio: bool = False
    too_large: bool = False


def notify_preparation(db: Session, user_id: UUID, conversation_id: UUID) -> None:
    db.execute(select(func.pg_notify(NOTIFICATION_CHANNEL, f"{user_id}:{conversation_id}")))


def enqueue_preparation(db: Session, user_id: UUID, conversation_id: UUID) -> None:
    # Serialize opt-in changes against intake without serializing concurrent conversations.
    enabled = db.scalar(
        select(User.auto_prepare_replies)
        .where(User.id == user_id, User.is_active)
        .with_for_update(read=True)
    )
    if not enabled:
        return
    statement = insert(ReplyPreparation).values(
        user_id=user_id,
        conversation_id=conversation_id,
        generation=1,
        status="queued",
        attempts=0,
        available_at=func.clock_timestamp() + DEBOUNCE,
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[ReplyPreparation.user_id, ReplyPreparation.conversation_id],
            set_={
                "generation": ReplyPreparation.generation + 1,
                "status": "queued",
                "attempts": 0,
                "available_at": statement.excluded.available_at,
                "queued_at": func.clock_timestamp(),
                "message_id": None,
                "read_version": None,
                "suggestion": None,
                "batch_draft": False,
                # An in-flight worker retains its lease until it yields or the lease expires.
            },
        )
    )
    notify_preparation(db, user_id, conversation_id)


def set_preparation_enabled(db: Session, user_id: UUID, enabled: bool) -> None:
    values = {"auto_prepare_replies": enabled}
    if not enabled:
        values.update(auto_send_started_at=None, auto_send_recipient=None, auto_send_gowa_account_id=None)
    db.execute(update(User).where(User.id == user_id).values(**values))
    if not enabled:
        affected = db.scalars(
            update(ReplyPreparation)
            .where(ReplyPreparation.user_id == user_id, ReplyPreparation.status != "idle")
            .values(
                generation=ReplyPreparation.generation + 1,
                status="idle",
                available_at=None,
                message_id=None,
                read_version=None,
                suggestion=None,
            )
            .returning(ReplyPreparation.conversation_id)
        ).all()
        for conversation_id in affected:
            notify_preparation(db, user_id, conversation_id)


def preparation_enabled(db: Session, user_id: UUID) -> bool:
    return bool(db.scalar(select(User.auto_prepare_replies).where(User.id == user_id)))


def lock_due_preparation(db: Session) -> ReplyPreparation | None:
    job = ReplyPreparation
    return db.scalar(
        select(job)
        .join(User, User.id == job.user_id)
        .where(
            User.is_active,
            User.auto_prepare_replies,
            job.available_at <= func.clock_timestamp(),
            or_(job.lease_until.is_(None), job.lease_until <= func.clock_timestamp()),
        )
        .order_by(job.available_at, job.conversation_id)
        .limit(1)
        .with_for_update(of=job, skip_locked=True)
    )


def lock_claim(
    db: Session, user_id: UUID, conversation_id: UUID, token: UUID
) -> ReplyPreparation | None:
    job = ReplyPreparation
    return db.scalar(
        select(job)
        .where(
            job.user_id == user_id, job.conversation_id == conversation_id, job.claim_token == token
        )
        .with_for_update()
    )


def _unanswered(user_id: UUID, conversation_id: UUID) -> tuple[ColumnElement[bool], ...]:
    last_outbound = (
        select(Message.message_timestamp, Message.id)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.direction == "outbound",
            Message.status != "failed",
        )
        .order_by(Message.message_timestamp.desc(), Message.id.desc())
        .limit(1)
        .correlate(None)
    )
    # WhatsApp timestamps are second-resolution. A linked phone reply observed
    # later in the same second must still fence an unanswered customer turn;
    # UUID order is arbitrary for those two rows.
    linked = aliased(Message)
    answered_on_phone = exists().where(
        linked.user_id == user_id,
        linked.conversation_id == conversation_id,
        linked.direction == "outbound",
        linked.provider_metadata["gowa_synced_outbound"].as_boolean().is_(True),
        linked.message_timestamp == Message.message_timestamp,
        or_(linked.created_at >= Message.created_at, linked.reply_to_id == Message.id),
    )
    return (
        Message.user_id == user_id,
        Message.conversation_id == conversation_id,
        Message.direction == "inbound",
        ~Message.is_historical,
        ~answered_on_phone,
        or_(
            ~exists(last_outbound),
            tuple_(Message.message_timestamp, Message.id) > last_outbound.scalar_subquery(),
        ),
    )


def owns_unanswered_message(
    db: Session, user_id: UUID, conversation_id: UUID, message_id: UUID
) -> bool:
    return bool(
        db.scalar(
            select(exists().where(*_unanswered(user_id, conversation_id), Message.id == message_id))
        )
    )


def read_version(db: Session, user_id: UUID, conversation_id: UUID) -> int | None:
    return db.scalar(
        select(Conversation.read_version)
        .join(User, User.id == Conversation.user_id)
        .where(
            Conversation.user_id == user_id,
            Conversation.id == conversation_id,
            User.is_active,
            User.auto_prepare_replies,
        )
    )


def current_preparation(
    db: Session,
    user_id: UUID,
    conversation_id: UUID,
) -> Row[tuple[int, ReplyPreparation | None]] | None:
    return db.execute(
        select(Conversation.read_version, ReplyPreparation)
        .join(User, User.id == Conversation.user_id)
        .outerjoin(
            ReplyPreparation,
            and_(
                ReplyPreparation.user_id == Conversation.user_id,
                ReplyPreparation.conversation_id == Conversation.id,
                or_(User.auto_prepare_replies, ReplyPreparation.batch_draft),
            ),
        )
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
    ).one_or_none()


def customer_burst(
    db: Session, user_id: UUID, conversation_id: UUID, *, auto_transcribe: bool
) -> CustomerBurst:
    """Evaluate the full unanswered burst before applying the worker's processing budget."""
    transcript = MessageTranscription
    attachment = MessageAttachment
    voice = Message.provider_metadata["media"]["voice"].as_boolean().is_(True)
    pending = exists().where(
        attachment.user_id == Message.user_id,
        attachment.message_id == Message.id,
        attachment.media_type == "audio",
        or_(
            exists().where(
                transcript.user_id == attachment.user_id,
                transcript.attachment_id == attachment.id,
                transcript.status.in_(("pending", "processing")),
            ),
            and_(auto_transcribe, voice, attachment.download_after.is_not(None)),
        ),
    )
    audio = Message.message_type == "audio"
    completed = (
        select(func.count().label("count"), func.min(transcript.transcription_text).label("body"))
        .where(
            transcript.user_id == Message.user_id,
            transcript.message_id == Message.id,
            transcript.status == "completed",
        )
        .lateral()
    )
    relevant_audio = and_(
        audio,
        or_(
            voice,
            exists().where(
                transcript.user_id == Message.user_id,
                transcript.message_id == Message.id,
            ),
        ),
    )
    text = and_(Message.message_type == "text", Message.content.bool_op("~")(r"\S"))
    usable_voice = and_(
        completed.c.count == 1,
        completed.c.body.bool_op("~")(r"\S"),
        func.length(completed.c.body) <= MAX_CUSTOMER_CHARS,
    )
    rows = db.execute(
        select(
            Message.id,
            func.bool_or(and_(audio, pending)).over().label("waiting"),
            func.bool_or(and_(relevant_audio, ~func.coalesce(usable_voice, False)))
            .over()
            .label("missing_audio"),
            func.count().over().label("burst_count"),
            func.sum(
                func.coalesce(func.octet_length(Message.content), 0)
                + func.coalesce(func.octet_length(completed.c.body), 0)
            )
            .over()
            .label("burst_bytes"),
            func.bool_or(and_(text, func.length(Message.content) > MAX_CUSTOMER_CHARS))
            .over()
            .label("oversized_text"),
            or_(and_(audio, usable_voice), text).label("readable"),
        )
        .select_from(Message)
        .outerjoin(completed, audio)
        .where(
            *_unanswered(user_id, conversation_id),
            or_(relevant_audio, text),
        )
        .order_by(Message.message_timestamp.desc(), Message.id.desc())
        .limit(BURST_LIMIT)
    ).all()
    if not rows:
        return CustomerBurst(latest_id=None)
    return CustomerBurst(
        latest_id=rows[0].id,
        readable_ids=tuple(row.id for row in reversed(rows) if row.readable),
        waiting=bool(rows[0].waiting),
        missing_audio=bool(rows[0].missing_audio),
        too_large=(
            rows[0].burst_count > BURST_LIMIT
            or rows[0].burst_bytes > BURST_BYTE_LIMIT
            or bool(rows[0].oversized_text)
        ),
    )
