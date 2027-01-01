import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contacts.models import Contact
from app.conversations.models import Message, MessageAttachment
from app.conversations.service import (
    AutomaticDispatchBlocked,
    ConversationNotFound,
    IdempotencyConflict,
    MessagingWindowClosed,
    OutdatedReply,
    OutgoingMessageForbidden,
    apply_delivery_status,
    send_attachment,
    send_resource_attachment,
    send_text,
)
from app.core.config import WhatsAppSettings
from app.resource_library.models import MessageResourceItem, Resource, ResourceItem
from app.resource_library.service import LibraryNotFound
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaFile, MediaStorage
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.schemas import WebhookStatus

NOW = datetime(2026, 12, 28, tzinfo=UTC)
CONTENT = "A test message"


@pytest.fixture
def outgoing():
    db = MagicMock(spec=Session)
    client = Mock(spec=WhatsAppCloudClient)
    settings = WhatsAppSettings(
        _env_file=None,
        waba_id="123",
        phone_number_id="456",
        api_version="v99.0",
        authorized_recipient="12025550100",
        display_number="12025550101",
        access_token="test-token",
        app_secret="test-secret",
        verify_token="test-verify",
    )
    account = WhatsAppAccount(
        id=uuid4(),
        user_id=uuid4(),
        waba_id=settings.waba_id,
        phone_number_id=settings.phone_number_id,
        is_active=True,
    )
    contact = Contact(user_id=account.user_id, whatsapp_id=settings.authorized_recipient)
    message = Message(
        id=uuid4(),
        user_id=account.user_id,
        conversation_id=uuid4(),
        message_timestamp=NOW,
        status="pending",
        content=CONTENT,
        message_type="text",
    )
    args = {
        "user_id": message.user_id,
        "conversation_id": message.conversation_id,
        "key": uuid4(),
        "content": CONTENT,
    }
    message.idempotency_key = args["key"]
    with (
        patch("app.conversations.service.datetime", wraps=datetime) as clock,
        patch(
            "app.conversations.service.get_outgoing_target", return_value=(account, contact)
        ) as target,
        patch("app.conversations.service.get_outgoing_by_key", return_value=None) as lookup,
        patch(
            "app.conversations.service.latest_inbound_at", return_value=NOW - timedelta(hours=1)
        ) as inbound,
        patch("app.conversations.service.insert_pending_message", return_value=message) as insert,
        patch("app.conversations.service.lock_outgoing_message", return_value=message),
        patch("app.conversations.service.link_waiting_replies") as replies,
        patch("app.conversations.service.record_outgoing_activity") as activity,
    ):
        clock.now.return_value = NOW
        yield SimpleNamespace(
            db=db,
            client=client,
            settings=settings,
            args=args,
            target=target,
            lookup=lookup,
            inbound=inbound,
            insert=insert,
            message=message,
            replies=replies,
            activity=activity,
            account=account,
            contact=contact,
        )


def test_pending_is_committed_before_sending_then_sent_is_persisted(outgoing):
    def accept(content, *, message_id):
        outgoing.db.begin.return_value.__exit__.assert_called_once_with(None, None, None)
        assert content == CONTENT
        assert message_id == outgoing.message.id
        return "wamid.test"

    outgoing.client.send_text.side_effect = accept

    with patch("app.realtime.service.connection_manager.publish") as publish:
        result, created = send_text(
            outgoing.db, outgoing.client, outgoing.settings, **outgoing.args
        )

    assert created
    assert result.status == "sent"
    assert result.whatsapp_message_id == "wamid.test"
    assert result.idempotency_key == outgoing.args["key"]
    assert [call.args[0].status for call in outgoing.db.add.call_args_list] == ["pending", "sent"]
    outgoing.activity.assert_called_once_with(
        outgoing.db,
        user_id=outgoing.message.user_id,
        conversation_id=outgoing.message.conversation_id,
        timestamp=NOW,
    )
    assert [item.args[1].type for item in publish.call_args_list] == [
        "message.status_updated",
        "conversation.updated",
        "message.sent",
        "conversation.updated",
    ]
    pending, _, sent, _ = (item.args[1] for item in publish.call_args_list)
    assert pending.data.status == "pending"
    for event in (pending, sent):
        assert event.data.idempotency_key == result.idempotency_key
        assert event.data.message_id == result.id
    assert all(item.args[0] == outgoing.message.user_id for item in publish.call_args_list)


@pytest.mark.parametrize("verified", [True, False])
def test_commercial_gowa_manual_send_requires_a_verified_customer(outgoing, verified):
    phone = "12025550102"
    outgoing.account.provider = "gowa"
    outgoing.account.phone_number_id = "gowa:lab"
    outgoing.account.phone_number = "12025550101"
    outgoing.account.gowa_jid = "12025550101@s.whatsapp.net"
    outgoing.contact.phone_number = phone
    device = {"api_key": "a" * 32, "webhook_secret": "b" * 32,
              "use_device_key_for_commercial_replies": True, "commercial_manual_replies": True}
    config = GoWASettings(
        _env_file=None, enabled=True, outbound_enabled=True,
        base_url="https://gowa.example.test", devices={"lab": device},
    )
    with (
        patch("app.conversations.service.GoWASettings", return_value=config),
        patch("app.conversations.service.GoWAClient") as transport,
        patch("app.conversations.service.production_recipient", return_value=phone if verified else None),
    ):
        send = transport.return_value.__enter__.return_value.send_text
        send.return_value = "provider-test"
        if verified:
            result, created = send_text(outgoing.db, None, None, **outgoing.args)
            assert created and result.status == "sent"
            assert transport.call_args.kwargs["recipient"] == phone
            send.assert_called_once_with(CONTENT, message_id=outgoing.message.id)
        else:
            with pytest.raises(OutgoingMessageForbidden):
                send_text(outgoing.db, None, None, **outgoing.args)
            transport.assert_not_called()


@pytest.mark.parametrize("resource", [False, True])
def test_guarded_send_stops_before_reserving_a_message_if_inbound_changed(outgoing, resource):
    args = outgoing.args | {"expected_read_version": 7}
    with (
        patch("app.conversations.service.lock_inbound_version", return_value=8) as lock,
        pytest.raises(OutdatedReply),
    ):
        if resource:
            args.pop("content")
            send_resource_attachment(
                outgoing.db, outgoing.client, outgoing.settings, Mock(), **args, item_id=uuid4()
            )
        else:
            send_text(outgoing.db, outgoing.client, outgoing.settings, **args)

    lock.assert_called_once_with(
        outgoing.db, user_id=args["user_id"], conversation_id=args["conversation_id"]
    )
    outgoing.insert.assert_not_called()
    assert not outgoing.client.mock_calls


def test_guarded_send_replays_an_existing_submission_even_after_inbound_changed(outgoing):
    outgoing.lookup.return_value = outgoing.message
    outgoing.message.status = "sent"
    with patch("app.conversations.service.lock_inbound_version", return_value=8):
        result, created = send_text(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            **outgoing.args,
            expected_read_version=7,
        )

    assert not created
    assert result.id == outgoing.message.id
    assert not outgoing.client.mock_calls


def test_send_response_preserves_a_status_that_arrived_first(outgoing):
    def accept(*_args, **_kwargs):
        outgoing.message.status = "delivered"
        outgoing.message.whatsapp_message_id = "wamid.test"
        return "wamid.test"

    outgoing.client.send_text.side_effect = accept

    result, created = send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)

    assert created
    assert result.status == "delivered"
    assert result.whatsapp_message_id == "wamid.test"
    assert [call.args[0].status for call in outgoing.db.add.call_args_list] == ["pending"]
    outgoing.activity.assert_not_called()


@pytest.mark.parametrize("concurrent", [False, True])
def test_same_key_returns_the_existing_message_without_sending(outgoing, concurrent):
    if concurrent:
        outgoing.insert.return_value = None
        outgoing.lookup.side_effect = [None, outgoing.message]
    else:
        outgoing.lookup.return_value = outgoing.message

    result, created = send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)

    assert not created
    assert result.id == outgoing.message.id
    assert result.idempotency_key == outgoing.args["key"]
    outgoing.client.send_text.assert_not_called()
    outgoing.db.add.assert_not_called()


def test_same_key_for_different_content_is_rejected(outgoing):
    outgoing.lookup.return_value = outgoing.message
    outgoing.args["content"] = "Different text"

    with pytest.raises(IdempotencyConflict):
        send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)

    outgoing.client.send_text.assert_not_called()


@pytest.mark.parametrize(
    ("condition", "error"),
    [
        ("missing_conversation", ConversationNotFound),
        ("incorrect_account", OutgoingMessageForbidden),
        ("incorrect_recipient", OutgoingMessageForbidden),
        ("no_inbound", MessagingWindowClosed),
        ("at_24_hours", MessagingWindowClosed),
        ("future_inbound", MessagingWindowClosed),
    ],
)
def test_blocked_requests_never_reserve_or_send(outgoing, condition, error):
    if condition == "missing_conversation":
        outgoing.target.return_value = None
    elif condition == "incorrect_account":
        outgoing.account.phone_number_id = "999"
    elif condition == "incorrect_recipient":
        outgoing.contact.whatsapp_id = "12025550102"
    elif condition == "no_inbound":
        outgoing.inbound.return_value = None
    elif condition == "at_24_hours":
        outgoing.inbound.return_value = NOW - timedelta(hours=24)
    elif condition == "future_inbound":
        outgoing.inbound.return_value = NOW + timedelta(seconds=1)

    with pytest.raises(error):
        send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)

    outgoing.insert.assert_not_called()
    outgoing.client.send_text.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (WhatsAppAPIError("Send text", "api", status_code=400, code=131047), "failed"),
        (WhatsAppAPIError("Send text", "timeout"), "pending"),
        (WhatsAppAPIError("Send text", "api", status_code=500, code=2), "pending"),
        (WhatsAppAPIError("Send text", "response", status_code=200), "pending"),
    ],
)
def test_send_failures_are_not_retried(outgoing, error, status):
    outgoing.client.send_text.side_effect = error

    result, _ = send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)
    outgoing.lookup.return_value = outgoing.message
    replayed, created = send_text(outgoing.db, outgoing.client, outgoing.settings, **outgoing.args)

    assert result.status == replayed.status == status
    assert not created
    outgoing.client.send_text.assert_called_once()
    outgoing.activity.assert_not_called()
    if status == "failed":
        assert outgoing.db.add.call_args.args[0].error_details["meta_code"] == 131047


def test_callback_can_resolve_pending_and_late_or_duplicate_status_cannot_regress(outgoing):
    def event(status: str) -> WebhookStatus:
        return WebhookStatus.model_validate(
            {
                "id": "wamid.test",
                "status": status,
                "timestamp": "1700000000",
                "recipient_id": outgoing.contact.whatsapp_id,
                "biz_opaque_callback_data": str(outgoing.message.id),
            }
        )

    events = []
    with (
        patch(
            "app.conversations.service.lock_outgoing_for_delivery", return_value=outgoing.message
        ) as lookup,
        patch("app.conversations.service.outgoing_status_exists", side_effect=[False, False, True]),
    ):
        for status in ("read", "delivered", "read"):
            apply_delivery_status(outgoing.db, outgoing.account, event(status), events=events)

    assert outgoing.message.whatsapp_message_id == "wamid.test"
    assert outgoing.message.status == "read"
    assert [item.args[0].status for item in outgoing.db.add.call_args_list] == ["read", "delivered"]
    assert [event.type for _, event in events] == [
        "message.sent",
        "message.status_updated",
        "conversation.updated",
    ]
    assert events[1][1].data.status == "read"
    assert events[1][1].data.idempotency_key == outgoing.args["key"]
    outgoing.activity.assert_called_once()
    lookup.assert_called_with(
        outgoing.db,
        user_id=outgoing.account.user_id,
        account_id=outgoing.account.id,
        provider_id="wamid.test",
        callback_id=outgoing.message.id,
        recipient_id=outgoing.contact.whatsapp_id,
    )


@pytest.mark.parametrize(
    ("failure", "status"),
    [(None, "sent"), ("upload", "failed"), ("send", "pending")],
)
def test_media_reservation_is_replayed_without_uploading_or_sending_again(
    outgoing, tmp_path, failure, status
):
    storage = MediaStorage(tmp_path / "media")
    args = {key: value for key, value in outgoing.args.items() if key != "content"}
    outgoing.client.upload_media.return_value = "123"
    outgoing.client.send_media.return_value = "wamid.media"
    if failure == "upload":
        outgoing.client.upload_media.side_effect = WhatsAppAPIError("Upload", "timeout")
    if failure == "send":
        outgoing.client.send_media.side_effect = WhatsAppAPIError("Send", "timeout")
    saved_attachment = MagicMock()

    def reserve(*_args, **kwargs):
        outgoing.message.message_type = kwargs["message_type"]
        outgoing.message.provider_metadata = kwargs["provider_metadata"]
        return outgoing.message

    outgoing.insert.side_effect = reserve
    with (
        storage.temporary() as path,
        patch(
            "app.conversations.service.owned_attachment",
            return_value=saved_attachment,
        ),
    ):
        path.write_bytes(b"already validated")
        media = MediaFile(path, "image/png", 17, "file-digest", "a.png")
        result, created = send_attachment(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            storage,
            **args,
            media=media,
            caption=CONTENT,
        )
        outgoing.lookup.return_value = outgoing.message
        replayed, replay_created = send_attachment(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            storage,
            **args,
            media=media,
            caption=CONTENT,
        )
        with pytest.raises(IdempotencyConflict):
            send_attachment(
                outgoing.db,
                outgoing.client,
                outgoing.settings,
                storage,
                **args,
                media=MediaFile(path, "image/png", 18, "different", "a.png"),
                caption=CONTENT,
            )

    assert created and not replay_created
    assert replayed == result
    assert result.status == status
    outgoing.client.upload_media.assert_called_once()
    assert outgoing.client.send_media.call_count == int(failure != "upload")


@pytest.mark.parametrize(
    ("scenario", "requests", "status"),
    [
        ("accepted", ["media", "messages"], "sent"),
        ("upload_fails", ["media"], "failed"),
        ("uncertain", ["media", "messages"], "pending"),
        ("stopped_after_upload", ["media"], "failed"),
    ],
)
def test_automatic_attachment_uses_real_pipeline_with_simulated_whatsapp(
    outgoing,
    tmp_path,
    scenario,
    requests,
    status,
):
    storage = MediaStorage(tmp_path / "media")
    item_id = uuid4()
    args = {key: value for key, value in outgoing.args.items() if key != "content"}
    calls = []
    file = storage.path(item_id)
    file.parent.mkdir()
    file.write_bytes(b"already validated")
    media = MediaFile(file, "image/png", 17, "file-digest", "a.png")

    def guard(_db, dispatching):
        if dispatching and scenario == "stopped_after_upload":
            raise AutomaticDispatchBlocked("stopped")

    def transport(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        calls.append(endpoint)
        if endpoint == "media":
            if scenario == "upload_fails":
                raise httpx.ReadTimeout("simulated upload failure")
            return httpx.Response(200, json={"id": "123"})
        payload = json.loads(request.content)
        assert payload["to"] == outgoing.settings.authorized_recipient
        assert payload["image"] == {"id": "123"}
        if scenario == "uncertain":
            raise httpx.ReadTimeout("simulated missing provider response")
        return httpx.Response(200, json={"messages": [{"id": "wamid.simulated"}]})

    with (
        WhatsAppCloudClient(outgoing.settings, transport=httpx.MockTransport(transport)) as client,
        patch("app.conversations.service.lock_shareable_file", return_value=media),
        patch("app.conversations.service.owned_attachment", return_value=Mock()),
    ):
        if scenario == "stopped_after_upload":
            with pytest.raises(AutomaticDispatchBlocked, match="stopped"):
                send_resource_attachment(
                    outgoing.db,
                    client,
                    outgoing.settings,
                    storage,
                    **args,
                    item_id=item_id,
                    dispatch_guard=guard,
                )
        else:
            send_resource_attachment(
                outgoing.db,
                client,
                outgoing.settings,
                storage,
                **args,
                item_id=item_id,
                dispatch_guard=guard,
            )

    assert calls == requests
    assert outgoing.message.status == status


def test_voice_retry_matches_original_recording_even_if_encoder_output_changes(outgoing, tmp_path):
    storage = MediaStorage(tmp_path / "media")
    key = outgoing.args["key"]
    outgoing.message.content = None
    outgoing.message.message_type = "audio"
    outgoing.message.provider_metadata = {
        "upload": {"sha256": "original", "mime": "audio/ogg", "filename": "note.ogg", "voice": True}
    }
    outgoing.lookup.return_value = outgoing.message
    media = MediaFile(
        tmp_path / "encoded",
        "audio/ogg",
        256,
        "different output",
        "note.ogg",
        voice=True,
        source_sha256="original",
    )

    result, created = send_attachment(
        outgoing.db,
        outgoing.client,
        outgoing.settings,
        storage,
        user_id=outgoing.message.user_id,
        conversation_id=outgoing.message.conversation_id,
        key=key,
        media=media,
        caption=None,
    )

    assert not created and result.id == outgoing.message.id
    assert result.idempotency_key == key
    outgoing.insert.assert_not_called()
    outgoing.client.upload_media.assert_not_called()
    outgoing.client.send_media.assert_not_called()


def test_failed_media_reservation_does_not_strand_a_promoted_file(outgoing, tmp_path):
    storage = MediaStorage(tmp_path / "media")
    args = {key: value for key, value in outgoing.args.items() if key != "content"}
    outgoing.db.flush.side_effect = SQLAlchemyError("could not reserve the attachment")

    with storage.temporary() as path:
        path.write_bytes(b"validated audio")
        media = MediaFile(path, "audio/mpeg", 15, "file-digest", "note.mp3")
        with pytest.raises(SQLAlchemyError):
            send_attachment(
                outgoing.db,
                outgoing.client,
                outgoing.settings,
                storage,
                **args,
                media=media,
                caption=None,
            )
        assert path.is_file()

    assert not list(storage.root.iterdir())
    outgoing.client.upload_media.assert_not_called()
    outgoing.client.send_media.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "mime", "filename", "message_type"),
    [
        ("audio", "audio/ogg", "voice.ogg", "audio"),
        ("photo", "image/png", "photo.png", "image"),
        ("video", "video/mp4", "video.mp4", "video"),
        ("document", "application/pdf", "specs.pdf", "document"),
    ],
)
def test_saved_media_uses_outbox_and_replays_even_after_library_removal(
    outgoing,
    tmp_path,
    kind,
    mime,
    filename,
    message_type,
):
    storage = MediaStorage(tmp_path / "media")
    item_id = uuid4()
    content = b"already validated on upload"
    item = ResourceItem(
        id=item_id,
        resource_id=uuid4(),
        user_id=outgoing.message.user_id,
        kind=kind,
        mime_type=mime,
        filename=filename,
        size_bytes=len(content),
        visibility="customer_facing",
    )
    outgoing.db.scalars.side_effect = [[Resource(id=item.resource_id)], [item]]
    args = {key: value for key, value in outgoing.args.items() if key != "content"}
    with storage.temporary() as path:
        path.write_bytes(content)
        path.replace(storage.path(item_id))

    def reserve(*_args, **kwargs):
        outgoing.message.content = kwargs["content"]
        outgoing.message.message_type = kwargs["message_type"]
        outgoing.message.provider_metadata = kwargs["provider_metadata"]
        return outgoing.message

    def upload(media):
        outgoing.db.begin.return_value.__exit__.assert_called_once_with(None, None, None)
        assert media.path != storage.path(item_id)
        assert media.path.read_bytes() == storage.path(item_id).read_bytes() == content
        assert media.type == message_type
        assert media.voice == (mime == "audio/ogg")
        return "123"

    outgoing.insert.side_effect = reserve
    outgoing.client.upload_media.side_effect = upload
    outgoing.client.send_media.return_value = "wamid.saved"
    with patch("app.conversations.service.owned_attachment", return_value=MagicMock()):
        result, created = send_resource_attachment(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            storage,
            **args,
            item_id=item_id,
        )

    assert created and result.status == "sent"
    assert outgoing.message.provider_metadata == {"upload": {"resource_item_id": str(item_id)}}
    stored = next(
        call.args[0]
        for call in outgoing.db.add.call_args_list
        if isinstance(call.args[0], MessageAttachment)
    )
    assert stored.message_id == result.id and stored.user_id == item.user_id
    assert stored.mime_type == mime and stored.filename == filename
    usage = next(
        call.args[0]
        for call in outgoing.db.add.call_args_list
        if isinstance(call.args[0], MessageResourceItem)
    )
    assert usage.message_id == result.id and usage.resource_item_id == item_id
    storage.path(item_id).unlink()
    assert storage.path(stored.id).read_bytes() == content

    outgoing.lookup.return_value = outgoing.message
    replay, replay_created = send_resource_attachment(
        outgoing.db,
        outgoing.client,
        outgoing.settings,
        storage,
        **args,
        item_id=item_id,
    )
    assert not replay_created and replay == result
    with pytest.raises(IdempotencyConflict):
        send_resource_attachment(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            storage,
            **args,
            item_id=uuid4(),
        )
    assert outgoing.db.scalars.call_count == 2
    stmt = outgoing.db.scalars.call_args.args[0]
    params = stmt.compile().params
    assert params["user_id_1"] == item.user_id and params["id_1"] == [item_id]
    assert params["visibility_1"] == "customer_facing" and params["kind_1"] == "text"
    outgoing.client.upload_media.assert_called_once()
    outgoing.client.send_media.assert_called_once()


@pytest.mark.parametrize(
    "condition", ["item_unavailable", "wrong_conversation", "closed_window", "missing_file"]
)
def test_saved_media_never_reserves_or_sends_when_access_or_storage_fails(
    outgoing, tmp_path, condition
):
    storage = MediaStorage(tmp_path / "media")
    item_id = uuid4()
    args = {key: value for key, value in outgoing.args.items() if key != "content"}
    outgoing.db.scalars.return_value = []
    expected = LibraryNotFound
    if condition == "wrong_conversation":
        outgoing.target.return_value = None
        expected = ConversationNotFound
    elif condition == "closed_window":
        outgoing.inbound.return_value = None
        expected = MessagingWindowClosed
    elif condition == "missing_file":
        resource_id = uuid4()
        outgoing.db.scalars.side_effect = [
            [Resource(id=resource_id)],
            [ResourceItem(id=item_id, resource_id=resource_id, mime_type="image/png")],
        ]

    with pytest.raises(expected):
        send_resource_attachment(
            outgoing.db,
            outgoing.client,
            outgoing.settings,
            storage,
            **args,
            item_id=item_id,
        )

    if condition in {"wrong_conversation", "closed_window"}:
        outgoing.db.scalars.assert_not_called()
    outgoing.insert.assert_not_called()
    outgoing.client.upload_media.assert_not_called()
    outgoing.client.send_media.assert_not_called()
