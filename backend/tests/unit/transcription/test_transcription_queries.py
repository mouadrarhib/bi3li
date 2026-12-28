from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.conversations.models import MessageAttachment
from app.transcription.queries import (
    NOTIFICATION_CHANNEL,
    enqueue_transcription,
    get_terminal_transcription,
    list_attachment_transcriptions,
    lock_due_transcription,
    lock_transcription_claim,
    notify_terminal_transcription,
)


def test_enqueue_is_idempotent_and_uses_the_attachment_owner_and_message():
    db = Mock(spec=Session)
    attachment = MessageAttachment(id=uuid4(), user_id=uuid4(), message_id=uuid4())

    enqueue_transcription(db, attachment)

    query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "ON CONFLICT ON CONSTRAINT uq_message_transcriptions_attachment DO NOTHING" in str(query)
    assert query.params["user_id"] == attachment.user_id
    assert query.params["message_id"] == attachment.message_id
    assert query.params["attachment_id"] == attachment.id


def test_worker_selects_one_due_row_and_skips_locked_rows():
    db = Mock(spec=Session)
    now = datetime.now(UTC)

    lock_due_transcription(db, now=now)

    query = db.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "available_at <=" in str(query)
    assert query.params["available_at_1"] == now
    assert "FOR UPDATE SKIP LOCKED" in str(query)
    assert query.params["param_1"] == 1


def test_claim_completion_requires_owner_and_current_token():
    db = Mock(spec=Session)
    transcription_id, user_id, token = uuid4(), uuid4(), uuid4()

    lock_transcription_claim(
        db, transcription_id=transcription_id, user_id=user_id, claim_token=token
    )

    query = db.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE" in str(query)
    assert query.params == {
        "id_1": transcription_id,
        "user_id_1": user_id,
        "status_1": "processing",
        "claim_token_1": token,
    }


def test_history_transcripts_are_selected_by_owner_and_attachment_ids():
    db = Mock(spec=Session)
    user_id, attachment_id = uuid4(), uuid4()

    list_attachment_transcriptions(db, user_id=user_id, attachment_ids=[attachment_id])

    query = db.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "message_transcriptions.user_id =" in str(query)
    assert "message_transcriptions.attachment_id IN" in str(query)
    assert query.params == {"user_id_1": user_id, "attachment_id_1": [attachment_id]}


def test_terminal_notification_is_sent_in_transaction_with_only_the_row_id():
    db = Mock(spec=Session)
    transcription_id = uuid4()

    notify_terminal_transcription(db, transcription_id)

    query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "pg_notify(" in str(query)
    assert list(query.params.values()) == [NOTIFICATION_CHANNEL, str(transcription_id)]
    db.commit.assert_not_called()


def test_notification_looks_up_only_terminal_rows_and_joins_on_owner():
    db = Mock(spec=Session)
    transcription_id = uuid4()

    get_terminal_transcription(db, transcription_id)

    query = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "messages.user_id = message_transcriptions.user_id" in str(query)
    assert "transcription_text" not in str(query)
    assert query.params == {"id_1": transcription_id, "status_1": ["completed", "failed"]}
