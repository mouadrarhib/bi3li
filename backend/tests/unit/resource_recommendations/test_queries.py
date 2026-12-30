from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.conversations.models import Message
from app.resource_recommendations.queries import (
    CustomerTurn,
    MessageUnavailable,
    conversation_context,
    customer_turn,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_owned_customer_audio_uses_the_completed_transcript():
    db = Mock()
    message = Message(
        id=uuid4(),
        user_id=uuid4(),
        conversation_id=uuid4(),
        message_timestamp=NOW,
        direction="inbound",
        message_type="audio",
        content=None,
    )
    db.scalar.return_value = message
    db.scalars.return_value.all.return_value = ["صيفط لي تصاور"]

    turn = customer_turn(db, message.user_id, message.conversation_id, message.id)

    assert turn == CustomerTurn(message.id, NOW, None, "voice_transcript", "صيفط لي تصاور")
    assert db.scalar.call_args.args[0].compile(dialect=postgresql.dialect()).params == {
        "user_id_1": message.user_id,
        "conversation_id_1": message.conversation_id,
        "id_1": message.id,
    }
    params = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect()).params
    assert params["user_id_1"] == message.user_id
    assert params["message_id_1"] == message.id
    assert params["status_1"] == "completed"


@pytest.mark.parametrize(
    ("message_type", "direction"), [("audio", "inbound"), ("text", "outbound")]
)
def test_rejects_missing_transcript_or_outbound_target(message_type, direction):
    db = Mock()
    user_id, conversation_id, message_id = uuid4(), uuid4(), uuid4()
    db.scalar.return_value = Message(
        id=message_id,
        user_id=user_id,
        direction=direction,
        message_type=message_type,
        content="not a customer request",
        message_timestamp=NOW,
    )
    db.scalars.return_value.all.return_value = []

    with pytest.raises(MessageUnavailable):
        customer_turn(db, user_id, conversation_id, message_id)


def test_missing_or_unowned_target_stops_before_context():
    db = Mock()
    db.scalar.return_value = None
    with pytest.raises(LookupError):
        customer_turn(db, uuid4(), uuid4(), uuid4())
    db.scalars.assert_not_called()


def test_recent_context_skips_failed_outbound_and_includes_an_older_quoted_turn():
    db = Mock()
    quoted = Message(
        id=uuid4(),
        direction="outbound",
        status="delivered",
        message_type="text",
        content="La Sandero",
        message_timestamp=NOW - timedelta(days=1),
    )
    earlier = Message(
        id=uuid4(),
        direction="inbound",
        message_type="text",
        content="Je cherche une citadine.",
    )
    failed = Message(
        id=uuid4(),
        direction="outbound",
        status="failed",
        message_type="text",
        content="La Clio",
    )
    db.scalars.return_value.all.return_value = [failed, earlier]
    turn = CustomerTurn(uuid4(), NOW, quoted.id, "text", "Sa fiche ?")
    user_id, conversation_id = uuid4(), uuid4()

    with patch("app.resource_recommendations.queries.lock_message", return_value=quoted) as load:
        context = conversation_context(db, user_id, conversation_id, turn)

    assert context == {
        "earlier_turns": [{"speaker": "inbound", "text": earlier.content}],
        "quoted_turn": {"speaker": "outbound", "text": quoted.content},
    }
    load.assert_called_once_with(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=quoted.id,
    )
    bound = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect()).params
    assert bound["user_id_1"] == user_id and bound["conversation_id_1"] == conversation_id
    assert (bound["param_1"], bound["param_2"]) == (turn.timestamp, turn.message_id)
