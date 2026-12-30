from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.resource_library.queries import selectable_resource_ids
from app.resource_recommendations import queries
from app.resource_recommendations.feedback import (
    record_feedback,
    summarize_feedback,
    track_suggestions,
)
from app.resource_recommendations.models import RecommendationReview
from app.resource_recommendations.schemas import RecommendationFeedback

FEEDBACK = "app.resource_recommendations.feedback"


@pytest.fixture
def unit():
    db = Mock()
    sessions = MagicMock()
    sessions.begin.return_value.__enter__.return_value = db
    return sessions, db


def test_tracks_validated_resource_and_inbox_ids(unit):
    sessions, db = unit
    user, conversation, message, resource = (uuid4() for _ in range(4))

    review_id = track_suggestions(
        sessions,
        user_id=user,
        conversation_id=conversation,
        message_id=message,
        resource_ids=[resource],
    )

    review = db.add.call_args.args[0]
    assert review.id == review_id
    assert (review.user_id, review.conversation_id, review.message_id) == (
        user,
        conversation,
        message,
    )
    assert review.suggested_resource_ids == [resource]
    assert review.outcome is None
    assert "content" not in RecommendationReview.__table__.columns


def test_unowned_review_cannot_be_updated(unit):
    sessions, db = unit
    db.scalar.return_value = None
    owner, review_id = uuid4(), uuid4()
    with pytest.raises(LookupError, match="Recommendation not found"):
        record_feedback(sessions, owner, review_id, RecommendationFeedback(action="dismiss"))

    stmt = db.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    assert stmt.params == {"user_id_1": owner, "id_1": review_id}
    assert "FOR UPDATE" in str(stmt)


def test_dismiss_accept_replace_and_retry_preserve_selected_resources(unit):
    sessions, db = unit
    owner, review_id, suggested, alternative = (uuid4() for _ in range(4))
    review = db.scalar.return_value = RecommendationReview(
        suggested_resource_ids=[suggested], selected_resource_ids=[]
    )
    dismiss = RecommendationFeedback(action="dismiss")
    record_feedback(sessions, owner, review_id, dismiss)
    assert review.outcome == "dismissed"

    with patch(
        f"{FEEDBACK}.selectable_resource_ids", side_effect=lambda _, __, ids: ids
    ) as allowed:
        first = RecommendationFeedback(action="select", selected_resource_ids=[suggested])
        record_feedback(sessions, owner, review_id, first)
        record_feedback(sessions, owner, review_id, first)
        assert review.outcome == "accepted"
        allowed.assert_called_once_with(db, owner, {suggested})

        replacement = RecommendationFeedback(action="select", selected_resource_ids=[alternative])
        record_feedback(sessions, owner, review_id, replacement)
        record_feedback(sessions, owner, review_id, dismiss)

    assert review.outcome == "replaced"
    assert set(review.selected_resource_ids) == {suggested, alternative}


def test_unavailable_or_foreign_selection_preserves_current_outcome(unit):
    sessions, db = unit
    owner, review_id, suggested, foreign = (uuid4() for _ in range(4))
    review = db.scalar.return_value = RecommendationReview(
        outcome="accepted", suggested_resource_ids=[suggested], selected_resource_ids=[suggested]
    )
    payload = RecommendationFeedback(action="select", selected_resource_ids=[foreign])
    with (
        patch(f"{FEEDBACK}.selectable_resource_ids", return_value=set()),
        pytest.raises(LookupError, match="Selected resource not found"),
    ):
        record_feedback(sessions, owner, review_id, payload)
    assert review.outcome == "accepted"
    assert review.selected_resource_ids == [suggested]


def test_resource_selection_uses_picker_visibility_and_owner(unit):
    _, db = unit
    db.scalars.return_value = []
    owner, resource = uuid4(), uuid4()
    assert selectable_resource_ids(db, owner, {resource}) == set()
    query = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(query)
    assert "resource_items.user_id = resources.user_id" in sql
    assert "resources.archived = false" in sql
    assert "vehicle_models.archived IS false" in sql
    assert query.params["user_id_1"] == owner
    assert query.params["visibility_1"] == "customer_facing"


@pytest.mark.parametrize(
    ("counts", "rate"),
    [({}, None), ({"replaced": 1}, 0), ({"accepted": 2, "dismissed": 1, "replaced": 1}, 0.5)],
)
def test_acceptance_counts_reviewed_suggestions_only(unit, counts, rate):
    sessions, db = unit
    db.execute.side_effect = [list(counts.items()), []]
    user_id = uuid4()

    result = summarize_feedback(sessions, user_id)

    assert result.acceptance_rate == rate
    assert result.replaced == counts.get("replaced", 0)
    scoped = db.execute.call_args_list[0].args[0].compile(dialect=postgresql.dialect())
    assert scoped.params["user_id_1"] == user_id
    assert "outcome IS NOT NULL" in str(scoped)


def test_corrections_resolve_titles_only_for_the_review_owner(unit):
    _, db = unit
    owner, original, replacement = (uuid4() for _ in range(3))
    db.execute.return_value = [(original, None, replacement, "New brochure", 2)]

    result = queries.frequent_corrections(db, owner, datetime.now(UTC))

    assert result[0].suggested_title is None
    assert result[0].selected_title == "New brochure"
    assert result[0].count == 2
    stmt = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert [stmt.params[f"user_id_{i}"] for i in (1, 2, 3)] == [owner] * 3
    assert stmt.params["outcome_1"] == "replaced"
    assert stmt.params["param_1"] == 5


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "select"},
        {"action": "dismiss", "selected_resource_ids": [str(uuid4())]},
        {"action": "select", "selected_resource_ids": [str(uuid4())] * 51},
        {"action": "accept", "text": "Do not collect conversation text"},
    ],
)
def test_invalid_feedback_payloads_are_rejected(payload):
    with pytest.raises(ValidationError):
        RecommendationFeedback.model_validate(payload)
