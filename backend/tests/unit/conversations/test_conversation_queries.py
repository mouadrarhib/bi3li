from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.conversations.models import Message
from app.conversations.queries import (
    clear_unread_if_version_matches,
    get_outgoing_target,
    insert_pending_message,
    list_attachments_for_messages,
    list_conversation_summaries,
    list_message_statuses,
    list_messages,
    lock_outgoing_for_delivery,
    record_incoming_activity,
)


@pytest.mark.parametrize("with_cursor", [False, True])
def test_list_messages_uses_scoped_keyset_pagination(with_cursor: bool) -> None:
    user_id, conversation_id, message_id = uuid4(), uuid4(), uuid4()
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    messages = [Message(user_id=user_id, conversation_id=conversation_id)]
    db = Mock(spec=Session)
    db.scalars.return_value.all.return_value = messages

    result = list_messages(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        before=(timestamp, message_id) if with_cursor else None,
        limit=10,
    )

    assert result is messages
    statement = db.scalars.call_args.args[0]
    sql = str(statement)
    assert (
        "WHERE messages.user_id = :user_id_1 AND messages.conversation_id = :conversation_id_1"
        in sql
    )
    assert "ORDER BY messages.message_timestamp DESC, messages.id DESC" in sql
    assert "OFFSET" not in sql
    params = statement.compile().params
    assert params["user_id_1"] == user_id
    assert params["conversation_id_1"] == conversation_id
    if with_cursor:
        assert "(messages.message_timestamp, messages.id) < (:param_1, :param_2)" in sql
        assert (params["param_1"], params["param_2"], params["param_3"]) == (
            timestamp,
            message_id,
            10,
        )
    else:
        assert " < " not in sql
        assert params["param_1"] == 10


@pytest.mark.parametrize("limit", [0, 101])
def test_list_messages_rejects_invalid_limits_before_querying(limit: int) -> None:
    db = Mock(spec=Session)
    user_id, conversation_id = uuid4(), uuid4()

    with pytest.raises(ValueError, match="Limit must be between"):
        list_messages(db, user_id=user_id, conversation_id=conversation_id, limit=limit)

    db.scalars.assert_not_called()


def test_list_messages_rejects_naive_cursor_before_querying() -> None:
    db = Mock(spec=Session)
    user_id, conversation_id, message_id = uuid4(), uuid4(), uuid4()

    with pytest.raises(ValueError, match="timezone-aware"):
        list_messages(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
            before=(datetime(2026, 1, 1), message_id),
        )

    db.scalars.assert_not_called()


def test_message_statuses_are_scoped_by_owner_and_message() -> None:
    db = Mock(spec=Session)
    db.scalars.return_value.all.return_value = []
    user_id, message_id = uuid4(), uuid4()

    result = list_message_statuses(db, user_id=user_id, message_id=message_id)

    assert result == []
    statement = db.scalars.call_args.args[0]
    assert (
        "WHERE message_statuses.user_id = :user_id_1 AND message_statuses.message_id = :message_id_1"
        in str(statement)
    )
    assert statement.compile().params == {"user_id_1": user_id, "message_id_1": message_id}


def test_attachment_history_loads_a_batch_scoped_to_the_owner() -> None:
    db = Mock(spec=Session)
    db.scalars.return_value.all.return_value = []
    user_id = uuid4()
    message_ids = [uuid4(), uuid4()]

    assert list_attachments_for_messages(db, user_id=user_id, message_ids=message_ids) == []

    db.scalars.assert_called_once()
    statement = db.scalars.call_args.args[0]
    assert "message_attachments.user_id = :user_id_1 AND message_attachments.message_id IN" in str(
        statement
    )
    assert statement.compile().params == {"user_id_1": user_id, "message_id_1": message_ids}


def test_outgoing_target_joins_owner_for_both_account_and_contact() -> None:
    db = Mock(spec=Session)
    user_id, conversation_id = uuid4(), uuid4()

    get_outgoing_target(db, user_id=user_id, conversation_id=conversation_id)

    query = db.execute.call_args.args[0]
    sql = str(query)
    assert "whatsapp_accounts.user_id = conversations.user_id" in sql
    assert "contacts.user_id = conversations.user_id" in sql
    assert "WHERE conversations.user_id = " in sql
    assert set(query.compile().params.values()) == {user_id, conversation_id}


def test_outgoing_reservation_and_delivery_use_database_concurrency_controls() -> None:
    db = Mock(spec=Session)
    user_id, conversation_id, account_id, callback_id, key = (uuid4() for _ in range(5))
    insert_pending_message(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        key=key,
        content="test text",
        timestamp=datetime(2026, 12, 28, tzinfo=UTC),
    )
    lock_outgoing_for_delivery(
        db,
        user_id=user_id,
        account_id=account_id,
        provider_id="wamid.test",
        callback_id=callback_id,
        recipient_id="12025550100",
    )

    insert, delivery = (call.args[0] for call in db.scalar.call_args_list)
    assert "ON CONFLICT ON CONSTRAINT uq_messages_owner_conversation_idempotency DO NOTHING" in str(
        insert
    )
    assert "messages.id = " in str(delivery)
    assert "contacts.whatsapp_id = " in str(delivery)
    assert "FOR UPDATE" in str(delivery)
    params = delivery.compile().params
    assert params["user_id_1"] == user_id
    assert params["whatsapp_account_id_1"] == account_id
    assert params["id_1"] == callback_id


@pytest.mark.parametrize("null_cursor", [False, True])
def test_conversation_summary_filters_and_orders_before_loading_previews(null_cursor: bool):
    db = Mock(spec=Session)
    user_id, account_id, conversation_id = uuid4(), uuid4(), uuid4()
    timestamp = None if null_cursor else datetime(2026, 12, 28, tzinfo=UTC)

    list_conversation_summaries(
        db,
        user_id=user_id,
        account_id=account_id,
        unread=False,
        search="A%_",
        before=(timestamp, conversation_id),
        limit=30,
    )

    db.execute.assert_called_once()
    query = db.execute.call_args.args[0]
    sql = str(query)
    assert "WHERE conversations.user_id = " in sql
    assert "conversations.whatsapp_account_id = " in sql
    assert "conversations.unread_count = " in sql
    assert "contacts.user_id = conversations.user_id" in sql
    assert "contacts.user_id = selected_conversations.user_id" in sql
    assert "messages.user_id = selected_conversations.user_id" in sql
    assert "ORDER BY conversations.last_message_at DESC NULLS LAST, conversations.id DESC" in sql
    assert "LEFT OUTER JOIN LATERAL" in sql
    assert list(query.compile().params.values()).count("A/%/_") == 2
    assert 31 in query.compile().params.values()
    if null_cursor:
        assert "conversations.last_message_at IS NULL AND conversations.id < " in sql
    else:
        assert "(conversations.last_message_at, conversations.id) < " in sql
        assert "OR conversations.last_message_at IS NULL" in sql


def test_read_update_and_incoming_increment_share_a_version_on_the_same_owner_row():
    db = Mock(spec=Session)
    ids = {"user_id": uuid4(), "conversation_id": uuid4()}

    clear_unread_if_version_matches(db, **ids, read_version=42)
    record_incoming_activity(db, **ids, timestamp=datetime(2026, 12, 28, tzinfo=UTC))

    read = db.scalar.call_args.args[0]
    incoming = db.execute.call_args.args[0]
    assert "conversations.read_version = " in str(read)
    assert read.compile().params["read_version_1"] == 42
    assert read.compile().params["unread_count"] == 0
    assert "read_version=(conversations.read_version +" in str(incoming)
    for statement in (read, incoming):
        assert statement.compile().params["user_id_1"] == ids["user_id"]
        assert statement.compile().params["id_1"] == ids["conversation_id"]
