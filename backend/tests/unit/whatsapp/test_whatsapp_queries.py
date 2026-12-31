from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.orm import Session

from app.conversations.models import Message
from app.conversations.queries import (
    find_reply_target,
    insert_incoming_message,
    link_waiting_replies,
    record_incoming_activity,
)
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.queries import get_whatsapp_account, resolve_webhook_account


def test_get_whatsapp_account_filters_by_owner_and_account() -> None:
    user_id, account_id = uuid4(), uuid4()
    account = WhatsAppAccount(id=account_id, user_id=user_id)
    db = Mock(spec=Session)
    db.scalar.return_value = account

    result = get_whatsapp_account(db, user_id=user_id, account_id=account_id)

    assert result is account
    db.scalar.assert_called_once()
    statement = db.scalar.call_args.args[0]
    assert "WHERE whatsapp_accounts.user_id = :user_id_1 AND whatsapp_accounts.id = :id_1" in str(
        statement
    )
    assert statement.compile().params == {"user_id_1": user_id, "id_1": account_id}


def test_webhook_account_lookup_requires_both_meta_ids_and_active_owner() -> None:
    db = Mock(spec=Session)

    resolve_webhook_account(db, waba_id="123", phone_number_id="456")

    statement = db.scalar.call_args.args[0]
    sql = str(statement)
    assert "JOIN users ON users.id = whatsapp_accounts.user_id" in sql
    assert "whatsapp_accounts.waba_id = " in sql
    assert "whatsapp_accounts.phone_number_id = " in sql
    assert "users.is_active IS true" in sql
    assert "whatsapp_accounts.is_active IS true" in sql
    assert statement.compile().params == {
        "provider_1": "meta", "waba_id_1": "123", "phone_number_id_1": "456",
    }


def test_reply_queries_are_scoped_to_owner_and_conversation() -> None:
    db = Mock(spec=Session)
    user_id, thread_id, message_id = uuid4(), uuid4(), uuid4()

    find_reply_target(db, user_id=user_id, conversation_id=thread_id, whatsapp_message_id="parent")
    link_waiting_replies(
        db,
        user_id=user_id,
        conversation_id=thread_id,
        message_id=message_id,
        whatsapp_message_id="parent",
    )

    for method in (db.scalar, db.execute):
        statement = method.call_args.args[0]
        assert "WHERE messages.user_id = " in str(statement)
        assert "AND messages.conversation_id = " in str(statement)
        assert statement.compile().params["user_id_1"] == user_id
        assert statement.compile().params["conversation_id_1"] == thread_id


def test_insert_handles_provider_id_conflicts_and_activity_is_atomic() -> None:
    db = Mock(spec=Session)
    db.scalar.return_value = None
    user_id, thread_id = uuid4(), uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    message = Message(
        user_id=user_id,
        conversation_id=thread_id,
        whatsapp_message_id="example",
        message_type="text",
        message_timestamp=now,
    )

    assert insert_incoming_message(db, message) is None
    record_incoming_activity(db, user_id=user_id, conversation_id=thread_id, timestamp=now)

    insert_sql = str(db.scalar.call_args.args[0])
    assert "ON CONFLICT ON CONSTRAINT uq_messages_whatsapp_message_id DO NOTHING" in insert_sql
    assert "RETURNING messages.id" in insert_sql
    activity_sql = str(db.execute.call_args.args[0])
    assert "unread_count=(conversations.unread_count +" in activity_sql
    assert "last_message_at=greatest(conversations.last_message_at," in activity_sql
    assert "WHERE conversations.user_id = " in activity_sql
