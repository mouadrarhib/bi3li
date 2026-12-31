import base64
import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.contacts.models import Contact
from app.conversations.history_service import (
    StaleReadVersion,
    get_conversation_history,
    get_message_history,
    mark_conversation_read,
)
from app.conversations.models import Conversation, Message, MessageAttachment
from app.conversations.pagination import InvalidCursor, cursor_scope, decode_cursor, encode_cursor
from app.conversations.schemas import ConversationFilters, HistoryPagination
from app.conversations.service import ConversationNotFound
from app.whatsapp.models import WhatsAppAccount

NOW = datetime(2026, 12, 28, 12, 0, 0, 123456, tzinfo=UTC)


def test_conversation_pages_keep_filters_and_use_last_returned_id_for_ties():
    db = MagicMock(spec=Session)
    user_id, account_id = uuid4(), uuid4()
    contact = Contact(
        id=uuid4(),
        user_id=user_id,
        whatsapp_id="12025550100",
        phone_number="12025550100",
        profile_name="Example",
    )
    account = WhatsAppAccount(
        id=account_id, user_id=user_id, phone_number="12025550101", is_active=True
    )
    rows = [
        (
            Conversation(
                id=UUID(int=value),
                user_id=user_id,
                status="open",
                last_message_at=NOW,
                unread_count=2,
                read_version=5,
            ),
            contact,
            account,
            {
                "id": uuid4(),
                "direction": "inbound",
                "message_type": "text",
                "preview": "Example text",
                "message_timestamp": NOW,
            },
            [{"id": uuid4(), "name": "Crédit", "color": "blue"}],
            None,
        )
        for value in (3, 2, 1)
    ]
    filters = ConversationFilters(account_id=account_id, unread=True, search="Example", limit=2)

    with patch(
        "app.conversations.history_service.list_conversation_summaries",
        side_effect=[rows, rows[2:]],
    ) as query:
        first = get_conversation_history(db, user_id=user_id, filters=filters)
        second = get_conversation_history(
            db, user_id=user_id, filters=filters.model_copy(update={"cursor": first.next_cursor})
        )

    assert first.has_more and first.next_cursor
    assert [item.id for item in first.items] == [UUID(int=3), UUID(int=2)]
    assert first.items[0].last_message.preview == "Example text"
    assert first.items[0].read_version == 5
    assert first.items[0].whatsapp_account.id == account_id
    assert first.items[0].labels[0].name == "Crédit"
    assert [item.id for item in second.items] == [UUID(int=1)]
    assert not second.has_more and second.next_cursor is None
    query.assert_called_with(
        db,
        user_id=user_id,
        account_id=account_id,
        unread=True,
        search="Example",
        limit=2,
        before=(NOW, UUID(int=2)),
        label_id=None,
    )


def test_permanent_label_is_passed_to_the_conversation_query():
    db = MagicMock(spec=Session)
    label_id = "system:human_assistance"
    with patch(
        "app.conversations.history_service.list_conversation_summaries", return_value=[]
    ) as query:
        page = get_conversation_history(
            db, user_id=uuid4(), filters=ConversationFilters(label_id=label_id)
        )
    assert page.model_dump() == {"items": [], "next_cursor": None, "has_more": False}
    assert query.call_args.kwargs["label_id"] == label_id


def test_invalid_scope_invalid_json_and_naive_timestamps_are_rejected():
    scope = cursor_scope("conversations", uuid4(), None, None, None)
    target = uuid4()
    null_time = encode_cursor(scope, None, target)
    assert decode_cursor(null_time, scope).timestamp is None
    assert decode_cursor(null_time, scope).id == target

    with pytest.raises(InvalidCursor):
        decode_cursor(null_time, cursor_scope("conversations", uuid4(), None, None, None))
    with pytest.raises(InvalidCursor):
        decode_cursor("not-json", scope)
    naive_time = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "scope": scope,
                    "timestamp": "2026-12-28T12:00:00",
                    "id": str(target),
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    with pytest.raises(InvalidCursor):
        decode_cursor(naive_time, scope)


def test_message_history_batches_related_data_for_page_only():
    db = MagicMock(spec=Session)
    user_id, conversation_id, parent_id = uuid4(), uuid4(), uuid4()
    messages = [
        Message(
            id=uuid4(),
            user_id=user_id,
            message_timestamp=NOW,
            direction="outbound",
            message_type="text",
            status="read",
            content="Example",
            reply_to_id=parent_id,
            idempotency_key=uuid4(),
        )
        for _ in range(3)
    ]
    attachment = MessageAttachment(
        id=uuid4(),
        user_id=user_id,
        message_id=messages[0].id,
        media_type="image",
        mime_type="image/png",
        storage_path="private path",
    )
    scope = cursor_scope("messages", user_id, conversation_id)
    before_id = uuid4()
    pagination = HistoryPagination(limit=2, cursor=encode_cursor(scope, NOW, before_id))

    with (
        patch("app.conversations.history_service.conversation_exists", return_value=True),
        patch("app.conversations.history_service.list_messages", return_value=messages) as query,
        patch(
            "app.conversations.history_service.list_attachments_for_messages",
            return_value=[attachment],
        ) as attachments,
        patch(
            "app.conversations.history_service.list_reply_previews",
            return_value=[(parent_id, "inbound", "text", "Prior message", NOW)],
        ) as replies,
    ):
        page = get_message_history(
            db, user_id=user_id, conversation_id=conversation_id, pagination=pagination
        )

    query.assert_called_once_with(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        before=(NOW, before_id),
        limit=2,
        lookahead=True,
    )
    attachments.assert_called_once_with(
        db, user_id=user_id, message_ids=[m.id for m in messages[:2]]
    )
    replies.assert_called_once_with(
        db, user_id=user_id, conversation_id=conversation_id, message_ids={parent_id}
    )
    assert page.has_more and decode_cursor(page.next_cursor, scope).id == messages[1].id
    assert page.items[0].status == "read"
    assert page.items[0].idempotency_key == messages[0].idempotency_key
    assert page.items[0].reply_to.preview == "Prior message"
    assert page.items[0].attachments[0].mime_type == "image/png"
    assert "storage_path" not in page.items[0].attachments[0].model_dump()


def test_message_history_does_not_load_messages_for_an_unowned_conversation():
    db = MagicMock(spec=Session)

    with (
        patch("app.conversations.history_service.conversation_exists", return_value=False),
        patch("app.conversations.history_service.list_messages") as query,
        pytest.raises(ConversationNotFound),
    ):
        get_message_history(
            db, user_id=uuid4(), conversation_id=uuid4(), pagination=HistoryPagination()
        )

    query.assert_not_called()


@pytest.mark.parametrize(
    ("changed", "exists", "error"),
    [(True, True, None), (False, True, StaleReadVersion), (False, False, ConversationNotFound)],
)
def test_mark_read_uses_observed_version_and_distinguishes_stale_and_unowned(
    changed, exists, error
):
    db = MagicMock(spec=Session)
    owner = {"user_id": uuid4(), "conversation_id": uuid4()}
    with (
        patch(
            "app.conversations.history_service.clear_unread_if_version_matches",
            return_value=changed,
        ) as clear,
        patch("app.conversations.history_service.conversation_exists", return_value=exists) as find,
        patch("app.realtime.service.connection_manager.publish") as publish,
    ):
        if error is None:
            mark_conversation_read(db, **owner, read_version=4)
            find.assert_not_called()
        else:
            with pytest.raises(error):
                mark_conversation_read(db, **owner, read_version=4)
            find.assert_called_once_with(db, **owner)

    clear.assert_called_once_with(db, **owner, read_version=4)
    db.begin.assert_called_once_with()
    if changed:
        publish.assert_called_once()
        user_id, event = publish.call_args.args
        assert user_id == owner["user_id"]
        assert event.type == "conversation.read"
        assert event.data.conversation_id == owner["conversation_id"]
    else:
        publish.assert_not_called()
