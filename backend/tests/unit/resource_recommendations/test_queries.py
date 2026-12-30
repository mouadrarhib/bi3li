from collections import namedtuple
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.conversations.models import Message
from app.resource_recommendations.queries import (
    EARLY_TURN_LIMIT,
    OLDER_VOICE_LIMIT,
    RECENT_TURN_LIMIT,
    SENT_VEHICLE_LIMIT,
    CustomerTurn,
    MessageUnavailable,
    conversation_context,
    customer_turn,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TurnRow = namedtuple("TurnRow", "id timestamp speaker source text")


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
    quoted = TurnRow(uuid4(), NOW - timedelta(days=1), "outbound", "text", "La Sandero")
    earlier = TurnRow(
        uuid4(), NOW - timedelta(minutes=1), "inbound", "text", "Je cherche une citadine."
    )
    db.execute.side_effect = [
        Mock(**{"first.return_value": quoted}),
        Mock(**{"all.return_value": [earlier]}),
        [],
    ]
    turn = CustomerTurn(uuid4(), NOW, quoted.id, "text", "Sa fiche ?")
    user_id, conversation_id = uuid4(), uuid4()

    context = conversation_context(db, user_id, conversation_id, turn)

    assert context == {
        "earlier_turns": [
            {"at": earlier.timestamp.isoformat(), "speaker": "inbound", "text": earlier.text}
        ],
        "quoted_turn": {
            "at": quoted.timestamp.isoformat(),
            "speaker": "outbound",
            "text": quoted.text,
        },
    }
    quoted_query, recent_query, _ = [
        call.args[0].compile(dialect=postgresql.dialect()) for call in db.execute.call_args_list
    ]
    assert quoted.id in quoted_query.params.values()
    params = recent_query.params
    assert params["user_id_1"] == user_id and params["conversation_id_1"] == conversation_id
    assert turn.timestamp in params.values() and turn.message_id in params.values()
    assert params["status_2"] == ["sent", "delivered", "read"]
    assert params["status_1"] == "completed"
    assert "btrim(" in str(recent_query)


def test_long_history_keeps_older_text_voice_and_sent_vehicle_references():
    db = Mock()
    user_id, conversation_id = uuid4(), uuid4()
    turn = CustomerTurn(uuid4(), NOW, None, "text", "Sift leya tssawer")
    recent = [
        TurnRow(uuid4(), NOW - timedelta(minutes=i + 1), "inbound", "text", "Salam")
        for i in range(RECENT_TURN_LIMIT)
    ]
    first = TurnRow(uuid4(), NOW - timedelta(days=2), "inbound", "text", "Je regarde l’Express.")
    note = TurnRow(uuid4(), NOW - timedelta(days=1), "inbound", "voice_transcript", "بغيت إكسبريس")
    sent_at = NOW - timedelta(hours=4)
    db.execute.side_effect = [
        Mock(**{"all.return_value": recent}),
        [first, note],
        [note],
        [("Renault", "Express Van", "Pictures", sent_at, False)],
    ]

    context = conversation_context(db, user_id, conversation_id, turn)

    assert len(context["earlier_turns"]) == RECENT_TURN_LIMIT
    assert [anchor["text"] for anchor in context["older_anchors"]] == [first.text, note.text]
    assert context["older_anchors"][1]["source"] == "voice_transcript"
    assert context["previously_sent"] == [
        {"at": sent_at.isoformat(), "vehicle": "Renault Express Van", "resource": "Pictures"}
    ]
    early, voice, sent = [
        call.args[0].compile(dialect=postgresql.dialect()) for call in db.execute.call_args_list[1:]
    ]
    assert EARLY_TURN_LIMIT in early.params.values()
    assert OLDER_VOICE_LIMIT in voice.params.values()
    assert SENT_VEHICLE_LIMIT in sent.params.values()
    assert sent.params["user_id_1"] == user_id
    assert sent.params["conversation_id_1"] == conversation_id
    assert sent.params["status_1"] == ["sent", "delivered", "read"]
    assert "DISTINCT ON (vehicle_models.id)" in str(sent)
    assert "messages.conversation_id = message_resource_items.conversation_id" in str(sent)


def test_quoted_saved_attachment_is_identified_when_it_has_no_caption():
    db = Mock()
    user_id, conversation_id, quoted_id = uuid4(), uuid4(), uuid4()
    turn = CustomerTurn(uuid4(), NOW, quoted_id, "voice_transcript", "صيفط ليا الفيشة ديال هادي")
    sent_at = NOW - timedelta(days=3)
    db.execute.side_effect = [
        Mock(**{"first.return_value": None}),
        Mock(**{"all.return_value": []}),
        [("Renault", "Express Van", "Interior photos", sent_at, True)],
    ]

    context = conversation_context(db, user_id, conversation_id, turn)

    assert "quoted_turn" not in context
    assert context["previously_sent"][0]["quoted"] is True
    assert (
        quoted_id
        in db.execute.call_args.args[0].compile(dialect=postgresql.dialect()).params.values()
    )
