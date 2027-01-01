from datetime import UTC, datetime
from unittest.mock import MagicMock, call, patch
from uuid import uuid4

from sqlalchemy.orm import Session

from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.schemas import IncomingBatch
from app.whatsapp.service import DuplicateIncomingMessage, process_incoming_batches


def test_processes_all_associated_batches_and_rolls_back_duplicates():
    account = WhatsAppAccount(id=uuid4(), user_id=uuid4())
    db = MagicMock(spec=Session)
    contact_id, conversation_id, parent_id, reply_id = (uuid4() for _ in range(4))
    timestamp = int(datetime.now(UTC).timestamp())
    text = {
        "id": "wamid.parent",
        "type": "text",
        "text": {"body": "example"},
        "from": "12025550100",
        "timestamp": str(timestamp - 1),
    }
    reply = {
        "id": "wamid.reply",
        "type": "document",
        "context": {"id": "wamid.parent"},
        "from": "12025550100",
        "timestamp": str(timestamp),
        "document": {
            "id": "123",
            "mime_type": "application/pdf",
            "filename": "example.pdf",
            "caption": "example attachment",
            "sha256": "example-digest",
        },
    }
    batch = IncomingBatch.model_validate(
        {
            "metadata": {"phone_number_id": "456"},
            "contacts": [
                {"wa_id": "12025550100", "profile": {"name": "Example"}},
                {"wa_id": "12025550101", "profile": {"name": "Someone else"}},
            ],
            "messages": [reply, text, text],
        }
    )

    with (
        patch(
            "app.whatsapp.service.resolve_webhook_account", side_effect=[None, account]
        ) as resolve,
        patch("app.whatsapp.service.upsert_whatsapp_contact", return_value=contact_id) as contact,
        patch(
            "app.whatsapp.service.get_or_create_conversation",
            side_effect=[
                (conversation_id, True),
                (conversation_id, False),
                (conversation_id, False),
            ],
        ) as thread,
        patch("app.whatsapp.service.find_reply_target", return_value=parent_id) as target,
        patch(
            "app.whatsapp.service.insert_incoming_message", side_effect=[parent_id, None, reply_id]
        ) as insert,
        patch("app.whatsapp.service.link_waiting_replies") as link,
        patch("app.whatsapp.service.record_incoming_activity") as activity,
        patch("app.realtime.service.connection_manager.publish") as publish,
    ):
        # The same phone number under a different WABA cannot resolve the owner.
        process_incoming_batches(db, [("999", batch), ("123", batch)])

    assert resolve.call_args_list == [
        call(db, waba_id="999", phone_number_id="456"),
        call(db, waba_id="123", phone_number_id="456"),
    ]
    assert (
        contact.call_args_list
        == [call(db, user_id=account.user_id, whatsapp_id="12025550100", profile_name="Example")]
        * 3
    )
    assert (
        thread.call_args_list
        == [call(db, user_id=account.user_id, account_id=account.id, contact_id=contact_id)] * 3
    )
    target.assert_called_once_with(
        db,
        user_id=account.user_id,
        conversation_id=conversation_id,
        whatsapp_message_id="wamid.parent",
    )
    saved = [attempt.args[1] for attempt in insert.call_args_list]
    assert [message.whatsapp_message_id for message in saved] == [
        "wamid.parent",
        "wamid.parent",
        "wamid.reply",
    ]
    assert all(message.user_id == account.user_id for message in saved)
    assert all(message.conversation_id == conversation_id for message in saved)
    assert saved[0].content == "example"
    assert saved[-1].reply_to_id == parent_id
    assert saved[-1].content == "example attachment"
    assert saved[-1].provider_metadata == {
        "reply_to_whatsapp_message_id": "wamid.parent",
        "media": {"sha256": "example-digest"},
    }
    attachment = db.add.call_args.args[0]
    assert attachment.user_id == account.user_id
    assert attachment.message_id == reply_id
    assert attachment.media_id == "123"
    assert attachment.filename == "example.pdf"
    assert attachment.storage_path is None
    assert attachment.download_after is not None
    assert db.add.call_count == 1
    assert link.call_count == 2
    assert activity.call_args_list == [
        call(
            db,
            user_id=account.user_id,
            conversation_id=conversation_id,
            timestamp=datetime.fromtimestamp(seconds, UTC),
        )
        for seconds in (timestamp - 1, timestamp)
    ]
    db.begin.assert_called_once_with()
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)
    exits = db.begin_nested.return_value.__exit__.call_args_list
    assert [exit_call.args[0] for exit_call in exits] == [None, DuplicateIncomingMessage, None]
    notifications = [notification.args[1] for notification in publish.call_args_list]
    assert [notification.type for notification in notifications] == [
        "conversation.created",
        "message.received",
        "conversation.updated",
        "message.received",
    ]
    assert [notifications[i].data.message_id for i in (1, 3)] == [parent_id, reply_id]
    assert all(notification.args[0] == account.user_id for notification in publish.call_args_list)


def test_batches_for_different_owners_with_same_sender_stay_separate():
    owner_a, owner_b = (WhatsAppAccount(id=uuid4(), user_id=uuid4()) for _ in range(2))
    db = MagicMock(spec=Session)
    batches = [
        (
            "123",
            IncomingBatch.model_validate(
                {
                    "metadata": {"phone_number_id": phone_id},
                    "messages": [
                        {
                            "id": message_id,
                            "from": "12025550100",
                            "timestamp": "1700000000",
                            "type": "text",
                            "text": {"body": "example"},
                        }
                    ],
                }
            ),
        )
        for phone_id, message_id in [("111", "wamid.a"), ("222", "wamid.b")]
    ]

    with (
        patch("app.whatsapp.service.resolve_webhook_account", side_effect=[owner_a, owner_b]),
        patch(
            "app.whatsapp.service.persist_incoming_message",
            return_value=(uuid4(), uuid4(), False),
        ) as persist,
    ):
        process_incoming_batches(db, batches)

    owners_by_message = {args[2].id: args[1].user_id for args, _ in persist.call_args_list}
    assert owners_by_message == {"wamid.a": owner_a.user_id, "wamid.b": owner_b.user_id}
