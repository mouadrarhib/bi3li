from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.resource_library.queries import selectable_resource_ids
from app.resource_recommendations import queries
from app.resource_recommendations.models import RecommendationReview
from app.resource_recommendations.schemas import (
    RecommendationFeedback,
    RecommendationFeedbackSummary,
)


def track_suggestions(
    sessions: sessionmaker[Session],
    *,
    user_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    resource_ids: list[UUID],
) -> UUID:
    review_id = uuid4()
    with sessions.begin() as db:
        db.add(
            RecommendationReview(
                id=review_id,
                user_id=user_id,
                conversation_id=conversation_id,
                message_id=message_id,
                suggested_resource_ids=resource_ids,
            )
        )
    return review_id


def record_feedback(
    sessions: sessionmaker[Session], user_id: UUID, review_id: UUID, payload: RecommendationFeedback
) -> None:
    with sessions.begin() as db:
        review = queries.lock_review(db, user_id, review_id)
        if review is None:
            raise LookupError("Recommendation not found.")
        if payload.action == "dismiss":
            # Closing the panel after choosing an item should not erase the decision.
            if review.outcome is None:
                review.outcome = "dismissed"
            return
        recorded = set(review.selected_resource_ids)
        added = set(payload.selected_resource_ids) - recorded
        if not added:
            return
        if selectable_resource_ids(db, user_id, added) != added:
            raise LookupError("Selected resource not found.")
        chosen = recorded | added
        review.selected_resource_ids = sorted(chosen)
        review.outcome = "accepted" if chosen <= set(review.suggested_resource_ids) else "replaced"


def summarize_feedback(
    sessions: sessionmaker[Session], user_id: UUID
) -> RecommendationFeedbackSummary:
    since = datetime.now(UTC) - timedelta(days=30)
    with sessions.begin() as db:
        counts = queries.outcome_counts(db, user_id, since)
        corrections = (
            queries.frequent_corrections(db, user_id, since) if counts.get("replaced") else []
        )
    accepted = counts.get("accepted", 0)
    total = sum(counts.values())
    return RecommendationFeedbackSummary(
        accepted=accepted,
        dismissed=counts.get("dismissed", 0),
        replaced=counts.get("replaced", 0),
        acceptance_rate=accepted / total if total else None,
        corrections=corrections,
    )
