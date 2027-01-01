from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, Select, all_, and_, case, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from app.conversations.models import Message
from app.customer_intelligence.queries import lock_message, lock_transcript
from app.resource_library.models import MessageResourceItem, Resource, ResourceItem, VehicleModel
from app.resource_recommendations.models import RecommendationReview
from app.resource_recommendations.schemas import RecommendationCorrection
from app.transcription.models import MessageTranscription

MAX_CUSTOMER_CHARS = 8_000
MAX_CONTEXT_CHARS = 800
RECENT_TURN_LIMIT = 8
EARLY_TURN_LIMIT = 4
OLDER_VOICE_LIMIT = 3
SENT_VEHICLE_LIMIT = 5
SENT_STATUSES = ("sent", "delivered", "read")


class MessageUnavailable(Exception):
    """The owned message is not an eligible customer source."""


@dataclass(frozen=True)
class CustomerTurn:
    message_id: UUID
    timestamp: datetime
    reply_to_id: UUID | None
    source: str
    text: str = field(repr=False)


def customer_turn(
    db: Session, user_id: UUID, conversation_id: UUID, message_id: UUID
) -> CustomerTurn:
    message = lock_message(
        db, user_id=user_id, conversation_id=conversation_id, message_id=message_id
    )
    if message.direction != "inbound" or message.is_historical:
        raise MessageUnavailable
    try:
        text = _message_text(db, message)
    except ValueError:
        raise MessageUnavailable from None
    if not text or not text.strip() or len(text) > MAX_CUSTOMER_CHARS:
        raise MessageUnavailable
    return CustomerTurn(
        message.id,
        message.message_timestamp,
        message.reply_to_id,
        "voice_transcript" if message.message_type == "audio" else "text",
        text,
    )


def _message_text(db: Session, message: Message) -> str | None:
    if message.direction == "inbound" and message.message_type == "audio":
        return lock_transcript(db, user_id=message.user_id, message_id=message.id)
    return message.content


def _before(turn: CustomerTurn) -> ColumnElement[bool]:
    return tuple_(Message.message_timestamp, Message.id) < (turn.timestamp, turn.message_id)


def _readable_turns(user_id: UUID, conversation_id: UUID, turn: CustomerTurn) -> Select:
    # As with the target voice note, only a single completed transcript is usable.
    transcript = (
        select(func.min(MessageTranscription.transcription_text).label("text"))
        .where(
            MessageTranscription.user_id == Message.user_id,
            MessageTranscription.message_id == Message.id,
            MessageTranscription.status == "completed",
        )
        .having(func.count() == 1)
        .lateral()
    )
    audio = Message.message_type == "audio"
    voice = and_(audio, transcript.c.text.is_not(None), func.btrim(transcript.c.text) != "")
    content = case(
        (voice, transcript.c.text),
        (and_(audio, Message.direction == "inbound"), None),
        else_=Message.content,
    )
    return (
        select(
            Message.id,
            Message.message_timestamp.label("timestamp"),
            Message.direction.label("speaker"),
            case((voice, "voice_transcript"), else_="text").label("source"),
            func.left(content, MAX_CONTEXT_CHARS).label("text"),
        )
        .select_from(Message)
        .outerjoin(transcript, audio)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            _before(turn),
            ~Message.is_historical,
            or_(Message.direction == "inbound", Message.status.in_(SENT_STATUSES)),
            func.btrim(content) != "",
        )
    )


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")


def _context_turn(timestamp: datetime, speaker: str, source: str, text: str) -> dict[str, str]:
    context = {"at": _timestamp(timestamp), "speaker": speaker, "text": text}
    if source == "voice_transcript":
        context["source"] = source
    return context


def _sent_vehicle_context(
    db: Session, user_id: UUID, conversation_id: UUID, turn: CustomerTurn
) -> list[dict[str, object]]:
    link = MessageResourceItem
    quoted = Message.id == turn.reply_to_id if turn.reply_to_id else literal(False)
    # Keep one dated reference per vehicle, so a photo burst does not crowd out alternatives.
    latest = (
        select(
            VehicleModel.make,
            VehicleModel.model,
            Resource.title,
            Message.message_timestamp.label("timestamp"),
            Message.id.label("message_id"),
            quoted.label("quoted"),
        )
        .select_from(link)
        .join(
            Message,
            and_(
                Message.user_id == link.user_id,
                Message.conversation_id == link.conversation_id,
                Message.id == link.message_id,
            ),
        )
        .join(
            ResourceItem,
            and_(ResourceItem.user_id == link.user_id, ResourceItem.id == link.resource_item_id),
        )
        .join(
            Resource,
            and_(Resource.user_id == link.user_id, Resource.id == ResourceItem.resource_id),
        )
        .join(
            VehicleModel,
            and_(
                VehicleModel.user_id == link.user_id, VehicleModel.id == Resource.vehicle_model_id
            ),
        )
        .where(
            link.user_id == user_id,
            link.conversation_id == conversation_id,
            Message.direction == "outbound",
            ~Message.is_historical,
            Message.status.in_(SENT_STATUSES),
            _before(turn),
        )
        .distinct(VehicleModel.id)
        .order_by(
            VehicleModel.id,
            quoted.desc(),
            Message.message_timestamp.desc(),
            Message.id.desc(),
            Resource.id,
        )
        .subquery()
    )
    rows = db.execute(
        select(latest.c.make, latest.c.model, latest.c.title, latest.c.timestamp, latest.c.quoted)
        .order_by(latest.c.quoted.desc(), latest.c.timestamp.desc(), latest.c.message_id.desc())
        .limit(SENT_VEHICLE_LIMIT)
    )
    return [
        {"at": _timestamp(timestamp), "vehicle": f"{make} {model}", "resource": title}
        | ({"quoted": True} if is_quoted else {})
        for make, model, title, timestamp, is_quoted in rows
    ]


def conversation_context(
    db: Session,
    user_id: UUID,
    conversation_id: UUID,
    turn: CustomerTurn,
    *,
    customer_burst: tuple[CustomerTurn, ...] = (),
) -> dict[str, object]:
    readable = _readable_turns(user_id, conversation_id, turn)
    if turn.reply_to_id is not None:
        quoted = db.execute(readable.where(Message.id == turn.reply_to_id)).first()
        readable = readable.where(Message.id != turn.reply_to_id)
    else:
        quoted = None
    if customer_burst:
        readable = readable.where(Message.id.not_in([item.message_id for item in customer_burst]))
    recent = db.execute(
        readable.order_by(Message.message_timestamp.desc(), Message.id.desc()).limit(
            RECENT_TURN_LIMIT
        )
    ).all()
    earlier = [((row.timestamp, row.id), _context_turn(*row[1:])) for row in recent]
    for item in customer_burst:
        entry = _context_turn(item.timestamp, "inbound", item.source, item.text)
        if item.message_id != turn.reply_to_id:
            earlier.append(((item.timestamp, item.message_id), entry))
    context: dict[str, object] = {"earlier_turns": [entry for _, entry in sorted(earlier)]}
    if quoted is not None:
        full_quote = next((item for item in customer_burst if item.message_id == quoted.id), None)
        context["quoted_turn"] = (
            _context_turn(full_quote.timestamp, "inbound", full_quote.source, full_quote.text)
            if full_quote is not None
            else _context_turn(*quoted[1:])
        )
    if len(recent) == RECENT_TURN_LIMIT:
        earliest_recent = recent[-1]
        older = readable.where(
            tuple_(Message.message_timestamp, Message.id)
            < (earliest_recent.timestamp, earliest_recent.id)
        ).subquery()
        early = select(older).order_by(older.c.timestamp, older.c.id).limit(EARLY_TURN_LIMIT)
        voice = (
            select(older)
            .where(older.c.source == "voice_transcript")
            .order_by(older.c.timestamp.desc(), older.c.id.desc())
            .limit(OLDER_VOICE_LIMIT)
        )
        anchors = {row.id: row for stmt in (early, voice) for row in db.execute(stmt)}
        if anchors:
            context["older_anchors"] = [
                _context_turn(*row[1:])
                for row in sorted(anchors.values(), key=lambda row: (row.timestamp, row.id))
            ]
    if references := _sent_vehicle_context(db, user_id, conversation_id, turn):
        context["previously_sent"] = references
    return context


def lock_review(db: Session, user_id: UUID, review_id: UUID) -> RecommendationReview | None:
    return db.scalar(
        select(RecommendationReview)
        .where(RecommendationReview.user_id == user_id, RecommendationReview.id == review_id)
        .with_for_update()
    )


def outcome_counts(db: Session, user_id: UUID, since: datetime) -> dict[str, int]:
    outcome = RecommendationReview.outcome
    rows = db.execute(
        select(outcome, func.count())
        .where(
            RecommendationReview.user_id == user_id,
            RecommendationReview.created_at >= since,
            outcome.is_not(None),
        )
        .group_by(outcome)
    )
    return {status: count for status, count in rows if status is not None}


def frequent_corrections(
    db: Session, user_id: UUID, since: datetime
) -> list[RecommendationCorrection]:
    review = RecommendationReview
    suggested = func.unnest(review.suggested_resource_ids).column_valued(
        "suggested_id", joins_implicitly=True
    )
    selected = func.unnest(review.selected_resource_ids).column_valued(
        "selected_id", joins_implicitly=True
    )
    count = func.count().label("count")
    pairs = (
        select(suggested.label("suggested"), selected.label("selected"), count)
        .select_from(review)
        .where(
            review.user_id == user_id,
            review.created_at >= since,
            review.outcome == "replaced",
            suggested != all_(review.selected_resource_ids),
            selected != all_(review.suggested_resource_ids),
        )
        .group_by(suggested, selected)
        .order_by(count.desc(), suggested, selected)
        .limit(5)
        .subquery()
    )
    original = aliased(Resource)
    replacement = aliased(Resource)
    rows = db.execute(
        select(
            pairs.c.suggested, original.title, pairs.c.selected, replacement.title, pairs.c.count
        )
        .select_from(pairs)
        .outerjoin(original, and_(original.id == pairs.c.suggested, original.user_id == user_id))
        .outerjoin(
            replacement, and_(replacement.id == pairs.c.selected, replacement.user_id == user_id)
        )
        .order_by(pairs.c.count.desc(), pairs.c.suggested, pairs.c.selected)
    )
    return [
        RecommendationCorrection(
            suggested_resource_id=suggested_id,
            suggested_title=original_title,
            selected_resource_id=selected_id,
            selected_title=replacement_title,
            count=frequency,
        )
        for suggested_id, original_title, selected_id, replacement_title, frequency in rows
    ]
