"""Replay sanitized milestone event shapes on an isolated PostgreSQL cluster."""

import base64
import hmac
import json
import os
import statistics
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from math import ceil
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.auth.dependencies import get_current_user
from app.auth.models import User
from app.auth.schemas import UserProfile
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment
from app.conversations.service import send_text
from app.core.config import ASRSettings, WhatsAppWebhookSettings
from app.customer_data.service import Subject, delivery_fingerprints, erase_rows, subject_rows
from app.customer_intelligence.fiche import read_fiche
from app.customer_intelligence.jobs import process_next_intelligence
from app.customer_intelligence.models import IntelligenceJob
from app.customer_intelligence.provider import DeepSeekExtractor
from app.db.session import get_db
from app.main import app
from app.operations.config import GIB
from app.operations.storage import DiskSpace
from app.reply_suggestions.models import ReplyPreparation
from app.reply_suggestions.preparation import process_next_preparation
from app.transcription.jobs import process_next_transcription
from app.transcription.models import MessageTranscription
from app.transcription.provider import Transcript
from app.transcription.queries import save_manual_transcript
from app.transcription.schemas import TranscriptionResult
from app.whatsapp.gowa_client import GoWAClient, GoWAHistoryMessage, send_message_id
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.gowa_router import get_gowa_settings
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_worker import download_next
from app.whatsapp.models import GoWADelivery, GoWAPendingReceipt, WhatsAppAccount
from app.whatsapp.router import get_webhook_settings

PREFIX = "/api/v1/whatsapp"
CUSTOMER = "12025550103"
PHONE = CUSTOMER + "@s.whatsapp.net"
LID = "121234567891234@lid"


@pytest.fixture
def sessions(postgres_at):
    with postgres_at() as (engine, _):
        yield sessionmaker(bind=engine)


@pytest.fixture
def lab(sessions):
    def session():
        with sessions() as db:
            yield db

    config = GoWASettings(
        _env_file=None,
        enabled=True,
        outbound_enabled=True,
        devices={
            slot: {
                "api_key": key * 32,
                "webhook_secret": secret * 32,
                "authorized_recipient": CUSTOMER,
            }
            for slot, key, secret in (("eval-a", "a", "b"), ("eval-b", "c", "d"))
        },
    )
    a, b, meta = uuid4(), uuid4(), uuid4()
    first, second = uuid4(), uuid4()
    with sessions.begin() as db:
        for owner_id in (first, second):
            db.add(
                User(
                    id=owner_id,
                    email=f"{owner_id}@example.com",
                    full_name="Lab",
                    hashed_password="-",
                )
            )
        db.flush()
        for slot, account, owner, number in (
            ("eval-a", a, first, "12025550101"),
            ("eval-b", b, second, "12025550102"),
        ):
            db.add(
                WhatsAppAccount(
                    id=account,
                    user_id=owner,
                    provider="gowa",
                    phone_number_id=f"gowa:{slot}",
                    waba_id="",
                    gowa_jid=number + "@s.whatsapp.net",
                    phone_number=number,
                )
            )
        db.add(
            WhatsAppAccount(
                id=meta,
                user_id=first,
                waba_id="987",
                phone_number_id="876",
                phone_number="12025550104",
            )
        )
    owner = UserProfile(id=first, email=f"{first}@example.com", full_name="Lab")
    with patch.dict(
        app.dependency_overrides,
        {
            get_db: session,
            get_current_user: lambda: owner,
            get_gowa_settings: lambda: config,
            get_webhook_settings: lambda: WhatsAppWebhookSettings(
                _env_file=None,
                verify_token="test",
                app_secret="e" * 32,
            ),
        },
    ):
        # No worker lifespans or external provider calls.
        yield TestClient(app), config, first, second, a, b, meta


def now():
    return datetime.now(UTC).replace(microsecond=0)


def signed(body: bytes, secret: str, *, now: int | None = None, request_id=None):
    timestamp = str(now if now is not None else int(datetime.now(UTC).timestamp()))
    return {
        "X-Hub-Signature-256": "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex(),
        "X-Webhook-Signature-256": "sha256="
        + hmac.digest(secret.encode(), timestamp.encode() + b"." + body, "sha256").hex(),
        "X-Webhook-Request-Id": str(request_id or uuid4()),
        "X-Webhook-Timestamp": timestamp,
    }


def gowa(
    client,
    slot="eval-a",
    *,
    secret=None,
    delivery=None,
    signed_at=None,
    kind="message",
    payload=None,
    device_id=None,
    jid=None,
    timestamp=None,
):
    data = json.dumps(
        {
            "event": kind,
            "device_id": device_id or slot,
            "device_jid": jid
            or (("12025550101" if slot == "eval-a" else "12025550102") + "@s.whatsapp.net"),
            "timestamp": (timestamp or now()).isoformat(),
            "payload": payload
            if payload is not None
            else {
                "id": "incoming",
                "chat_id": PHONE,
                "from": PHONE,
                "body": "Synthetic inbound text",
                "is_from_me": False,
            },
        }
    ).encode()
    return client.post(
        f"{PREFIX}/gowa/webhook/{slot}",
        content=data,
        headers=signed(
            data,
            secret or ("b" if slot == "eval-a" else "d") * 32,
            request_id=delivery,
            now=signed_at,
        ),
    )


def test_scoped_webhooks_dedup_and_post_commit_publication(lab, sessions):
    client, _, first, second, a, _, _ = lab
    delivery = uuid4()
    timestamp = now()
    assert gowa(client, secret="d" * 32).status_code == 403
    assert gowa(client, device_id="eval-b").status_code == 403
    assert gowa(client, jid="12025550102@s.whatsapp.net").status_code == 403
    assert gowa(client, signed_at=int(timestamp.timestamp()) - 121).status_code == 403
    assert client.get(f"{PREFIX}/gowa/accounts/{lab[5]}/status").status_code == 404
    with patch("app.whatsapp.gowa_service.apply_gowa_event", side_effect=SQLAlchemyError):
        assert gowa(client, delivery=delivery, timestamp=timestamp).status_code == 503
    with sessions() as db:
        assert db.get(GoWADelivery, (a, delivery)) is None
    notifications = []

    def observe(owner_id, event):
        if event.type == "message.received":
            with sessions() as db:
                written = db.get(Message, event.data.message_id)
                assert written is not None and written.user_id == owner_id
            notifications.append(owner_id)

    with patch("app.realtime.service.connection_manager.publish", side_effect=observe):
        assert gowa(client, delivery=delivery, timestamp=timestamp).status_code == 204
        assert gowa(client, delivery=delivery, timestamp=timestamp).status_code == 204
        assert gowa(client, timestamp=timestamp).status_code == 204
        assert (
            gowa(client, delivery=delivery, kind="device.connected", payload={}).status_code == 403
        )
        assert gowa(client, "eval-b").status_code == 204
    assert notifications == [first, second]
    with sessions() as db:
        messages = db.scalars(select(Message).where(Message.user_id.in_([first, second]))).all()
        assert len(messages) == 2 and len({m.whatsapp_message_id for m in messages}) == 2
        assert all(m.direction == "inbound" for m in messages)


@pytest.mark.parametrize(("provider", "accepted_status"), [("meta", 200), ("gowa", 204)])
def test_webhook_disk_full_at_commit_is_not_acknowledged_and_retry_persists(
    lab, sessions, provider, accepted_status,
):
    client, _, owner, _, account_id, _, _ = lab
    timestamp = now()
    delivery = uuid4()
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{
        "id": "987", "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "876"},
            "messages": [{
                "id": "wamid.synthetic-disk-full", "from": CUSTOMER, "timestamp": str(int(timestamp.timestamp())),
                "type": "text", "text": {"body": "Synthetic inbound text"},
            }],
        }}],
    }]}).encode()

    def send():
        if provider == "gowa":
            return gowa(client, delivery=delivery, timestamp=timestamp)
        return client.post(f"{PREFIX}/webhook", content=body, headers=signed(body, "e" * 32))

    with sessions.begin() as db:
        db.execute(text(
            "CREATE FUNCTION simulate_full_disk() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION USING ERRCODE = '53100', MESSAGE = 'simulated disk full'; END; $$"
        ))
        db.execute(text(
            "CREATE CONSTRAINT TRIGGER simulate_failed_commit AFTER INSERT ON messages "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION simulate_full_disk()"
        ))

    with (
        patch("app.realtime.service.connection_manager.publish") as publish,
        patch("app.operations.telemetry.record_storage_failure") as alert,
    ):
        assert send().status_code == 503
        alert.assert_called_once_with("database")
        publish.assert_not_called()

    with sessions.begin() as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
        assert db.get(GoWADelivery, (account_id, delivery)) is None
        db.execute(text("ALTER TABLE messages DISABLE TRIGGER simulate_failed_commit"))

    assert send().status_code == accepted_status
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Message).where(Message.user_id == owner)) == 1


def test_lid_phone_alias_linked_phone_direction_and_out_of_order_receipts(lab, sessions):
    client, _, first, _, _, _, _ = lab
    assert (
        gowa(
            client,
            payload={
                "id": "lid-only",
                "chat_id": LID,
                "from": LID,
                "body": "Hello",
                "is_from_me": False,
            },
        ).status_code
        == 204
    )
    assert (
        gowa(
            client,
            payload={
                "id": "phone-alias",
                "chat_id": PHONE,
                "from": PHONE,
                "from_lid": LID,
                "body": "Hello again",
                "is_from_me": False,
            },
        ).status_code
        == 204
    )
    ack = {"ids": ["phone-send"], "chat_id": PHONE, "from": PHONE}
    assert (
        gowa(client, kind="message.ack", payload={**ack, "receipt_type": "read"}).status_code == 204
    )
    assert (
        gowa(
            client,
            payload={
                "id": "phone-send",
                "chat_id": PHONE,
                "is_from_me": True,
                "body": "Manual phone reply",
                "replied_to_id": "phone-alias",
            },
        ).status_code
        == 204
    )
    assert (
        gowa(client, kind="message.ack", payload={**ack, "receipt_type": "delivered"}).status_code
        == 204
    )
    with sessions() as db:
        messages = list(db.scalars(select(Message).where(Message.user_id == first)))
        assert len(messages) == 3 and len({row.conversation_id for row in messages}) == 1
        (outbound,) = [row for row in messages if row.direction == "outbound"]
        assert outbound.status == "read" and outbound.reply_to_id is not None
        conversation = db.get(Conversation, outbound.conversation_id)
        assert conversation.unread_count == 2 and conversation.read_version == 2
        assert db.get(Contact, conversation.contact_id).phone_number == CUSTOMER
        assert (
            db.scalar(
                select(func.count())
                .select_from(GoWAPendingReceipt)
                .where(
                    GoWAPendingReceipt.account_id == conversation.whatsapp_account_id,
                )
            )
            == 0
        )


def test_gowa_linked_phone_fences_preparation_but_keeps_customer_fiche(lab, sessions, tmp_path):
    client, _, owner, _, _, _, _ = lab
    with sessions.begin() as db:
        db.get(User, owner).auto_prepare_replies = True
    timestamp = now()
    customer = {"id": "city", "chat_id": PHONE, "from": PHONE, "body": "Fès", "is_from_me": False}
    phone = {"id": "manual", "chat_id": PHONE, "body": "Bien reçu.", "is_from_me": True}
    for payload in (customer, customer, phone, phone):
        assert gowa(client, payload=payload, timestamp=timestamp).status_code == 204

    with sessions.begin() as db:
        conversation = db.scalar(select(Conversation).where(Conversation.user_id == owner))
        conversation_id = conversation.id
        assert conversation.unread_count == 1
        job = db.get(ReplyPreparation, (owner, conversation_id))
        assert job.generation == 1
        job.available_at = func.clock_timestamp()
        intelligence_job, = db.scalars(select(IntelligenceJob)).all()
        intelligence_job.available_at = func.clock_timestamp()

    calls = []

    def recorded_completion(request):
        context = json.loads(json.loads(request.content)["messages"][1]["content"])
        calls.append(context["new_evidence"]["text"])
        content = json.dumps({"v": 3, "items": [{
            "type": "fact", "field": "city", "value": "Fès", "q": "Fès",
            "by": "customer", "mode": "asserted", "p": 0.97,
        }]})
        return httpx.Response(200, json={"choices": [
            {"message": {"content": content}, "finish_reason": "stop"}
        ]})

    storage = MediaStorage(tmp_path)
    with httpx.Client(transport=httpx.MockTransport(recorded_completion)) as http:
        provider = DeepSeekExtractor(http, model="deepseek-flash", thinking="enabled", extraction_version=3)
        assert process_next_preparation(sessions, provider, storage, {}, auto_transcribe=True)
        assert calls == []
        assert process_next_intelligence(sessions, provider)
        assert not process_next_intelligence(sessions, provider)
    assert calls == ["Fès"]
    fiche = read_fiche(sessions, user_id=owner, conversation_id=conversation_id)
    city = next(field for field in fiche.profile if field.field == "city")
    assert city.value == "Fès" and city.evidence.speaker == "customer"


def test_gowa_automatic_activation_requires_flag_and_owned_account(lab, sessions):
    client, config, owner, _, account, other, meta = lab
    endpoint = "/api/v1/account/automatic-sending"
    with sessions.begin() as db:
        db.get(User, owner).auto_prepare_replies = True
    config.devices["eval-a"].auto_send_test_recipient = CUSTOMER
    with patch("app.whatsapp.automatic_target.GoWASettings", return_value=config):
        assert client.patch(f"{endpoint}?account_id={account}", json={"enabled": True}).status_code == 409
        config.automatic_enabled = True
        for unauthorized in (other, meta):
            assert client.patch(
                f"{endpoint}?account_id={unauthorized}", json={"enabled": True}
            ).status_code == 409
        ready = client.get(f"{endpoint}?account_id={account}").json()
        assert ready["test_recipient_configured"] and not ready["enabled"]
        enabled = client.patch(f"{endpoint}?account_id={account}", json={"enabled": True})
        assert enabled.status_code == 200 and enabled.json()["enabled"]
        assert client.get(endpoint).json()["enabled"]
        config.automatic_enabled = False
        assert not client.get(endpoint).json()["enabled"]
        assert client.patch(endpoint, json={"enabled": False}).status_code == 200
    with sessions() as db:
        user = db.get(User, owner)
        assert user.auto_send_started_at is user.auto_send_gowa_account_id is None


def test_outbound_ambiguous_send_is_not_retried_and_history_recovers(lab, sessions):
    client, config, first, _, a, _, _ = lab
    assert gowa(client).status_code == 204
    with sessions() as db:
        conversation_id = db.scalar(
            select(Conversation.id).where(Conversation.whatsapp_account_id == a)
        )
    go_id = None
    posts = []

    def http(request):
        nonlocal go_id
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "code": "SUCCESS",
                    "results": {
                        "device_id": "eval-a",
                        "jid": "12025550101@s.whatsapp.net",
                        "is_logged_in": True,
                        "is_connected": True,
                    },
                },
            )
        posts.append(request)
        go_id = send_message_id(
            "12025550101@s.whatsapp.net", UUID(request.headers["Idempotency-Key"])
        )
        raise httpx.ReadTimeout("synthetic ambiguous outbound")

    def transport(*args, **kwargs):
        return GoWAClient(*args, **kwargs, transport=httpx.MockTransport(http))

    key = uuid4()
    with (
        patch("app.conversations.service.GoWASettings", return_value=config),
        patch("app.conversations.service.GoWAClient", side_effect=transport),
    ):
        for created in (True, False):
            with sessions() as db:
                message, made = send_text(
                    db,
                    None,
                    None,
                    user_id=first,
                    conversation_id=conversation_id,
                    key=key,
                    content="Test",
                )
            assert made == created and message.status == "pending"
    assert len(posts) == 1 and go_id
    with sessions.begin() as db:
        db.get(User, first).auto_prepare_replies = True
    with patch(
        "app.whatsapp.gowa_client.GoWAClient.history",
        return_value=(
            [
                GoWAHistoryMessage(
                    id=go_id, chat_jid=PHONE, timestamp=now(), is_from_me=True, content="Test"
                ),
                GoWAHistoryMessage(
                    id="recovered",
                    chat_jid=PHONE,
                    timestamp=now(),
                    is_from_me=False,
                    media_type="audio",
                ),
            ],
            False,
        ),
    ):
        passes = [
            client.post(
                f"{PREFIX}/gowa/conversations/{conversation_id}/reconcile",
                json={
                    "since": (now() - timedelta(hours=1)).isoformat(),
                },
            )
            .raise_for_status()
            .json()["applied"]
            for _ in range(2)
        ]
    assert passes == [1, 0]
    assert gowa(client, payload={
        "id": "recovered", "chat_id": PHONE, "from": PHONE, "audio": "synthetic",
        "is_from_me": False,
    }).status_code == 204
    with sessions.begin() as db:
        audio = db.scalars(select(Message).where(
            Message.conversation_id == conversation_id, Message.message_type == "audio",
        )).one()
        assert audio.is_historical
        attachment_id = db.scalar(select(MessageAttachment.id).where(MessageAttachment.message_id == audio.id))
        save_manual_transcript(
            db, user_id=first, attachment_id=attachment_id,
            result=TranscriptionResult(text="Outage message", language="fr", processing_duration_seconds=1),
        )
        assert db.get(IntelligenceJob, audio.id) is None
        assert db.get(ReplyPreparation, (first, conversation_id)) is None
    with sessions() as db:
        recovered = db.get(Message, message.id)
        assert recovered.status == "sent"
        assert (
            db.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == conversation_id)
            )
            == 3
        )


@pytest.mark.parametrize(
    ("kind", "auto_transcribe"),
    [("image", True), ("audio", True), ("audio", False)],
    ids=["image", "voice-auto-enabled", "voice-auto-disabled"],
)
def test_gowa_media_job_stores_verified_bytes_once(lab, sessions, tmp_path, kind, auto_transcribe):
    client, config, first, _, _, _, _ = lab
    if kind == "image":
        source = BytesIO()
        Image.new("RGB", (1, 1)).save(source, format="PNG")
        content, mime = source.getvalue(), "image/png"
    else:
        content = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
            "-c:a", "libopus", "-f", "ogg", "pipe:1",
        ])
        mime = "audio/ogg"
        with sessions.begin() as db:
            db.get(User, first).auto_prepare_replies = True
    raw_id = f"shape-{kind}"
    payload = {
        "id": raw_id,
        "chat_id": PHONE,
        "from": PHONE,
        "is_from_me": False,
        kind: "/statics/media/ignored",
        "media_info": {
            "mime_type": mime,
            "file_length": len(content),
            "file_sha256": base64.b64encode(sha256(content).digest()).decode(),
            "ptt": kind == "audio",
        },
    }
    assert gowa(client, payload=payload).status_code == 204
    assert gowa(client, payload=payload).status_code == 204
    with sessions() as db:
        assert not db.scalars(select(MessageTranscription)).all()
    requested = []

    def http(request):
        requested.append(request.url.path)
        if request.url.path == "/devices/eval-a/status":
            data = {
                "device_id": "eval-a",
                "jid": "12025550101@s.whatsapp.net",
                "is_connected": True,
                "is_logged_in": True,
            }
        elif request.url.path == f"/message/{raw_id}/download":
            assert request.url.params["phone"] == PHONE
            data = {
                "message_id": raw_id,
                "media_type": kind,
                "file_size": len(content),
                "file_url": f"{config.base_url}/statics/media/test?device_id=eval-a&sig=fixture",
            }
        else:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/octet-stream"},
                stream=httpx.ByteStream(content),
            )
        return httpx.Response(200, json={"code": "SUCCESS", "results": data})

    storage = MediaStorage(tmp_path)
    with (
        patch("app.operations.storage.filesystem_space", return_value=DiskSpace(99.6, GIB // 2)) as disk,
        patch(
            "app.whatsapp.media_worker.GoWAClient",
            side_effect=lambda *args, **kwargs: GoWAClient(
                *args, **kwargs, transport=httpx.MockTransport(http)
            ),
        ),
        sessions() as db,
    ):
        assert not download_next(db, None, None, storage, gowa=config, auto_transcribe=auto_transcribe)
        assert not requested
        with db.begin():
            queued, = db.scalars(select(MessageAttachment)).all()
            assert queued.download_after is not None and queued.download_attempts == 0
        disk.return_value = DiskSpace(92.3, 9 * GIB)
        assert download_next(db, None, None, storage, gowa=config, auto_transcribe=auto_transcribe)
        assert not download_next(
            db, None, None, storage, gowa=config, auto_transcribe=auto_transcribe
        )

    should_enqueue = kind == "audio" and auto_transcribe
    with sessions() as db:
        attachment, = db.scalars(
            select(MessageAttachment).where(MessageAttachment.user_id == first)
        ).all()
        assert attachment.download_after is None and attachment.file_size == len(content)
        assert attachment.mime_type == mime and storage.path(attachment.id).read_bytes() == content
        jobs = db.scalars(select(MessageTranscription)).all()
        if should_enqueue:
            pending, = jobs
            assert pending.status == "pending"
            assert pending.attachment_id == attachment.id and pending.message_id == attachment.message_id
            assert pending.available_at is not None
        else:
            assert jobs == []

    if should_enqueue:
        class RecordedASR:
            def transcribe(self, wav: bytes) -> Transcript:
                assert wav.startswith(b"RIFF")
                return Transcript("Bonjour, je suis à Fès.", "French")

        with (
            patch("app.operations.storage.filesystem_space", return_value=DiskSpace(99.6, GIB // 2)),
            sessions() as db,
        ):
            assert process_next_transcription(db, storage, RecordedASR(), ASRSettings(_env_file=None))
            assert not process_next_transcription(db, storage, RecordedASR(), ASRSettings(_env_file=None))

        with sessions() as db:
            transcript, = db.scalars(select(MessageTranscription)).all()
            assert transcript.status == "completed" and transcript.message_id == attachment.message_id
            assert db.get(IntelligenceJob, transcript.message_id) is not None
            job, = db.scalars(select(ReplyPreparation)).all()
            assert job.status == "queued"
    assert requested == [
        "/devices/eval-a/status",
        f"/message/{raw_id}/download",
        "/statics/media/test",
    ]


def test_account_reconciliation_can_recover_first_message_without_importing_another_chat(
    lab, sessions
):
    client, _, owner, _, account, other, _ = lab
    body = {"chat": PHONE, "since": (now() - timedelta(hours=1)).isoformat()}
    target = f"{PREFIX}/gowa/accounts/{account}/reconcile"
    with patch(
        "app.whatsapp.gowa_client.GoWAClient.history",
        return_value=(
            [
                GoWAHistoryMessage(
                    id="first", chat_jid=PHONE, timestamp=now(), is_from_me=False, content="First"
                ),
                GoWAHistoryMessage(
                    id="foreign",
                    chat_jid="12025550199@s.whatsapp.net",
                    timestamp=now(),
                    is_from_me=False,
                    content="Foreign",
                ),
            ],
            False,
        ),
    ) as history:
        assert (
            client.post(f"{PREFIX}/gowa/accounts/{other}/reconcile", json=body).status_code == 404
        )
        assert not history.called
        result = client.post(target, json=body).raise_for_status().json()
        assert result == {"examined": 2, "applied": 1, "truncated": False}
    with sessions() as db:
        (row,) = db.scalars(select(Message).where(Message.user_id == owner))
        assert row.content == "First" and row.provider_metadata["history_recovered"] is True


def test_erased_gowa_message_cannot_reappear_via_another_alias(lab, sessions):
    client, _, owner, _, _, _, _ = lab
    assert (
        gowa(
            client,
            payload={
                "id": "erased",
                "chat_id": LID,
                "from": LID,
                "body": "Hello",
                "is_from_me": False,
            },
        ).status_code
        == 204
    )
    with sessions.begin() as db:
        contact = db.scalar(select(Contact.id).where(Contact.user_id == owner))
        subject = Subject(owner, contact)
        erase_rows(db, subject, delivery_fingerprints(dict(subject_rows(db, subject))))
    assert (
        gowa(
            client,
            payload={
                "id": "erased",
                "chat_id": PHONE,
                "from": PHONE,
                "body": "Hello",
                "is_from_me": False,
            },
        ).status_code
        == 204
    )
    with sessions() as db:
        assert (
            db.scalar(select(func.count()).select_from(Message).where(Message.user_id == owner))
            == 0
        )
        assert (
            db.scalar(select(func.count()).select_from(Contact).where(Contact.user_id == owner))
            == 0
        )


def test_migration_preserves_existing_meta_bindings(postgres_at):
    from alembic import command

    with postgres_at("6a5d173cb404") as (engine, config):
        from sqlalchemy import text

        owner = uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users (id,email,full_name,hashed_password) VALUES (:id,'legacy@example.com','Legacy','-')"
                ),
                {"id": owner},
            )
            connection.execute(
                text(
                    "INSERT INTO whatsapp_accounts (id,user_id,phone_number,phone_number_id,waba_id)"
                    " VALUES (:id,:owner,'12025550104','876','987')"
                ),
                {"id": uuid4(), "owner": owner},
            )
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            assert connection.execute(
                text("SELECT provider, waba_id, phone_number_id, gowa_jid FROM whatsapp_accounts")
            ).one() == ("meta", "987", "876", None)
            command.downgrade(config, "6a5d173cb404")
            command.upgrade(config, "head")
            command.check(config)


def test_provider_replay_benchmark(lab):
    client = lab[0]
    samples = {"meta": [], "gowa": []}
    publish = {"meta": [], "gowa": []}
    start = 0.0
    selected = "gowa"
    # Only the approved synthetic token is used from private records. IDs,
    # account/chat details and timestamps are regenerated on the disposable DB.
    trace = os.getenv("BI3LI_GOWA_REPLAY_TRACE")
    token = "m1262-in-01"
    if trace:
        records = Path(trace).read_text().splitlines()
        sample = next(
            row
            for raw in records
            if (row := json.loads(raw)).get("token") == token
            and row.get("kind") == "webhook"
            and row.get("outgoing") is False
        )
        assert sample["event"] == "message" and sample["attempt"] == "1"
    body_text = f"{token} synthetic replay"

    def observe(_owner, event):
        if event.type == "message.received":
            publish[selected].append((perf_counter() - start) * 1000)

    with patch("app.realtime.service.connection_manager.publish", side_effect=observe):
        for index in range(41):
            order = ("meta", "gowa") if index % 2 else ("gowa", "meta")
            for selected in order:
                start = perf_counter()
                if selected == "gowa":
                    result = gowa(
                        client,
                        payload={
                            "id": f"replay-{index}",
                            "chat_id": PHONE,
                            "from": PHONE,
                            "is_from_me": False,
                            "body": body_text,
                        },
                    )
                    assert result.status_code == 204
                else:
                    body = json.dumps(
                        {
                            "object": "whatsapp_business_account",
                            "entry": [
                                {
                                    "id": "987",
                                    "changes": [
                                        {
                                            "field": "messages",
                                            "value": {
                                                "metadata": {"phone_number_id": "876"},
                                                "messages": [
                                                    {
                                                        "id": f"wamid.synthetic-{index}",
                                                        "from": CUSTOMER,
                                                        "timestamp": str(int(now().timestamp())),
                                                        "type": "text",
                                                        "text": {"body": body_text},
                                                    }
                                                ],
                                            },
                                        }
                                    ],
                                }
                            ],
                        }
                    ).encode()
                    result = client.post(
                        f"{PREFIX}/webhook", content=body, headers=signed(body, "e" * 32)
                    )
                    assert result.status_code == 200
                samples[selected].append((perf_counter() - start) * 1000)
    for metric, timings in (("ack", samples), ("post_commit_publish", publish)):
        for provider, values in timings.items():
            assert len(values) == 41
            values = sorted(values[1:])
            print(
                f"{provider} {metric} n={len(values)} p50={statistics.median(values):.2f} ms "
                f"p95={values[ceil(0.95 * len(values)) - 1]:.2f} ms max={values[-1]:.2f} ms"
            )
