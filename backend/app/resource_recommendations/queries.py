from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import all_, and_, func, select
from sqlalchemy.orm import Session, aliased

from app.conversations.models import Message
from app.conversations.queries import list_messages
from app.customer_intelligence.queries import lock_message, lock_transcript
from app.resource_library.models import Resource
from app.resource_recommendations.models import RecommendationReview
from app.resource_recommendations.schemas import RecommendationCorrection

MAX_CUSTOMER_CHARS = 8_000
MAX_CONTEXT_CHARS = 1_000
HISTORY_LIMIT = 6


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
    if message.direction != "inbound":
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


def _context_turn(db: Session, message: Message) -> dict[str, str] | None:
    if message.direction == "outbound" and message.status not in {"sent", "delivered", "read"}:
        return None
    try:
        text = _message_text(db, message)
    except ValueError:
        return None  # An earlier voice note may not have a completed transcript yet.
    if text and text.strip():
        return {"speaker": message.direction, "text": text[:MAX_CONTEXT_CHARS]}
    return None


def conversation_context(
    db: Session, user_id: UUID, conversation_id: UUID, turn: CustomerTurn
) -> dict[str, object]:
    boundary = (turn.timestamp, turn.message_id)
    history = list_messages(
        db, user_id=user_id, conversation_id=conversation_id, before=boundary, limit=HISTORY_LIMIT
    )
    context: dict[str, object] = {
        "earlier_turns": [
            item
            for message in reversed(history)
            if message.id != turn.reply_to_id and (item := _context_turn(db, message))
        ]
    }
    if turn.reply_to_id is not None:
        quoted = next((message for message in history if message.id == turn.reply_to_id), None)
        if quoted is None:
            quoted = lock_message(
                db, user_id=user_id, conversation_id=conversation_id, message_id=turn.reply_to_id
            )
        if (quoted.message_timestamp, quoted.id) < boundary and (item := _context_turn(db, quoted)):
            context["quoted_turn"] = item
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
