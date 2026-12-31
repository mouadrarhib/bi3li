from threading import Event
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from psycopg import Notify, OperationalError
from sqlalchemy.orm import Session

from app.transcription.notifications import (
    _listen,
    relay_fiche_notification,
    relay_preparation_notification,
    relay_transcription_notification,
)
from app.transcription.queries import NOTIFICATION_CHANNEL


def test_fiche_notifications_include_only_owner_scoped_conversation_and_revision():
    owner, conversation = uuid4(), uuid4()
    with patch("app.transcription.notifications.connection_manager.publish") as publish:
        relay_fiche_notification(f"{owner}:{conversation}:0")
        relay_fiche_notification(f"{owner}:{conversation}:invalid")
        relay_fiche_notification(f"{owner}:{conversation}:17")

    publish.assert_called_once()
    user_id, event = publish.call_args.args
    assert user_id == owner
    assert event.type == "fiche.updated"
    assert event.data.model_dump() == {"conversation_id": conversation, "revision": 17}


def test_preparation_notifications_send_only_an_owner_scoped_invalidation():
    user, thread = uuid4(), uuid4()
    with patch("app.transcription.notifications.connection_manager.publish") as publish:
        relay_preparation_notification(f"invalid:{thread}")
        relay_preparation_notification(f"{user}:{thread}")

    publish.assert_called_once()
    owner, event = publish.call_args.args
    assert owner == user
    assert event.type == "reply_preparation.updated"
    assert event.data.model_dump() == {"conversation_id": thread}


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_notification_uses_committed_owner_and_only_exposes_identifiers(status):
    db = MagicMock(spec=Session)
    transcription_id, owner_id, conversation_id, message_id, attachment_id = (
        uuid4() for _ in range(5)
    )
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    with (
        patch("app.transcription.notifications.get_session_factory", return_value=factory),
        patch(
            "app.transcription.notifications.get_terminal_transcription",
            return_value=(owner_id, conversation_id, message_id, attachment_id, status),
        ) as read,
        patch("app.transcription.notifications.connection_manager.publish") as publish,
    ):
        relay_transcription_notification(str(transcription_id))

    read.assert_called_once_with(db, transcription_id)
    user_id, event = publish.call_args.args
    assert user_id == owner_id
    assert event.type == f"transcription.{status}"
    assert event.data.model_dump() == {
        "conversation_id": conversation_id,
        "message_id": message_id,
        "attachment_id": attachment_id,
        "transcription_id": transcription_id,
    }


def test_notification_rejects_untrusted_payload_and_ignores_missing_terminal_rows():
    with (
        patch("app.transcription.notifications.get_session_factory") as factory,
        patch(
            "app.transcription.notifications.get_terminal_transcription", return_value=None
        ) as read,
        patch("app.transcription.notifications.connection_manager.publish") as publish,
    ):
        relay_transcription_notification('{"user_id":"spoofed"}')
        factory.assert_not_called()

        relay_transcription_notification(str(uuid4()))

    read.assert_called_once()
    publish.assert_not_called()


def test_listener_subscribes_to_postgres_and_relays_notifications():
    stop = Event()
    connection = Mock()
    notification = Notify(channel=NOTIFICATION_CHANNEL, payload=str(uuid4()), pid=42)
    connection.notifies.return_value = iter([notification])
    with (
        patch("app.transcription.notifications.DatabaseSettings") as settings,
        patch("app.transcription.notifications.psycopg.connect") as connect,
        patch(
            "app.transcription.notifications.relay_transcription_notification",
            side_effect=lambda _payload: stop.set(),
        ) as relay,
    ):
        settings.return_value.url.translate_connect_args.return_value = {"dbname": "mocked_db"}
        connect.return_value.__enter__.return_value = connection

        _listen(stop)

    connect.assert_called_once_with(dbname="mocked_db", autocommit=True, connect_timeout=3)
    assert connection.execute.call_args.args[0].as_string() == 'LISTEN "bi3li_transcription"'
    relay.assert_called_once_with(notification.payload)


def test_listener_requests_a_history_resync_only_after_listening_again():
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    disconnected = MagicMock()
    disconnected.__enter__.return_value.execute.side_effect = OperationalError()
    reconnected = MagicMock()
    listen = reconnected.__enter__.return_value.execute

    def require_resync():
        listen.assert_called_once()
        stop.is_set.return_value = True

    with (
        patch("app.transcription.notifications.DatabaseSettings") as settings,
        patch(
            "app.transcription.notifications.psycopg.connect",
            side_effect=[disconnected, reconnected],
        ) as connect,
        patch(
            "app.transcription.notifications.connection_manager.require_resync",
            side_effect=require_resync,
        ) as resync,
    ):
        settings.return_value.url.translate_connect_args.return_value = {"dbname": "mocked_db"}
        _listen(stop)

    assert connect.call_count == 2
    resync.assert_called_once()
