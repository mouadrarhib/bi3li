import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi import HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.assistance.models import ConversationAssistance
from app.auth.models import User
from app.auth.schemas import UserProfile
from app.conversations.models import Conversation, Message, MessageAttachment
from app.conversations.service import send_text
from app.core.config import WhatsAppSettings
from app.customer_intelligence.fiche import edit_field, read_fiche
from app.customer_intelligence.fiche_schemas import EditFicheField
from app.customer_intelligence.jobs import MAX_ATTEMPTS, process_next_intelligence
from app.customer_intelligence.models import IntelligenceJob
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import PROMPT, DeepSeekExtractor
from app.customer_intelligence.queries import FICHE_CHANNEL, notify_fiche
from app.reply_suggestions.models import ReplyPreparation
from app.reply_suggestions.preparation import _claim, process_next_preparation
from app.reply_suggestions.prompts import SUGGEST_REPLY
from app.reply_suggestions.queries import set_preparation_enabled
from app.reply_suggestions.router import get_prepared_reply
from app.reply_suggestions.service import suggest_reply
from app.resource_library.models import Resource, ResourceItem
from app.transcription.jobs import TranscriptionClaim, _finish_claim
from app.transcription.models import MessageTranscription
from app.transcription.queries import save_manual_transcript
from app.transcription.schemas import TranscriptionResult
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.media import MediaStorage
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.schemas import IncomingBatch
from app.whatsapp.service import process_incoming_batches


@pytest.fixture
def sessions(postgres_at):
    # These worker probes observe the whole queue, including other owners' jobs.
    with postgres_at() as (engine, _):
        yield sessionmaker(bind=engine)


@dataclass(frozen=True)
class Inbox:
    sessions: sessionmaker[Session]
    user: UserProfile
    phone_id: str
    waba_id: str

    def incoming(self, *messages):
        batch = IncomingBatch.model_validate(
            {
                "metadata": {"phone_number_id": self.phone_id},
                "messages": messages,
            }
        )
        with self.sessions() as db:
            process_incoming_batches(db, [(self.waba_id, batch)])
            return db.scalar(select(Conversation.id).where(Conversation.user_id == self.user.id))

    def ready_at_past(self, conversation_id, *, expired=False):
        with self.sessions.begin() as db:
            job = db.get(ReplyPreparation, (self.user.id, conversation_id))
            job.available_at = func.clock_timestamp() - timedelta(seconds=1)
            if expired:
                job.lease_until = job.available_at

    def read(self, conversation_id):
        with self.sessions() as db:
            return get_prepared_reply(conversation_id, Response(), self.user, db)


@pytest.fixture
def inbox_factory(sessions):
    def create(*, enabled=True):
        asset = str(uuid4().int)
        with sessions.begin() as db:
            user = User(
                email=f"{asset}@example.test",
                full_name="Salesperson",
                hashed_password="!",
                auto_prepare_replies=enabled,
            )
            db.add(user)
            db.flush()
            db.add(
                WhatsAppAccount(
                    user_id=user.id,
                    phone_number="+212600000000",
                    phone_number_id=asset,
                    waba_id=asset,
                )
            )
            return Inbox(
                sessions, UserProfile.model_validate(user, from_attributes=True), asset, asset
            )

    return create


def incoming(index, *, voice=False):
    return {
        "id": uuid4().hex,
        "from": "212600000001",
        "timestamp": str(int((datetime.now(UTC) - timedelta(hours=1)).timestamp()) + index),
        **(
            {"type": "audio", "audio": {"id": "123", "voice": True, "mime_type": "audio/ogg"}}
            if voice
            else {"type": "text", "text": {"body": f"Message {index}"}}
        ),
    }


@pytest.fixture
def ai():
    calls = []
    reply = Mock(
        side_effect=lambda context: {
            "kind": "follow_up",
            "language": "fr",
            "draft": context["customer_message"]["text"],
            "approved_text_id": None,
            "supporting_resource_ids": [item["id"] for item in context["resources"]],
        }
    )

    def respond(request):
        payload = json.loads(request.content)
        system, data = payload["messages"]
        context = json.loads(data["content"])
        calls.append((system["content"], context))
        if system["content"] == PROMPT:
            output = {"schema_version": "2", "operations": []}
        else:
            assert system["content"] == SUGGEST_REPLY
            assert context["guidance"] == {"sales_playbook": "Mock guidance"}
            output = reply(context)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(output)}},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        yield DeepSeekExtractor(client, model="mock", extraction_version=2), calls, reply


@pytest.fixture
def run(sessions, ai):
    def process():
        return process_next_preparation(
            sessions,
            ai[0],
            Mock(spec=MediaStorage),
            {"sales_playbook": "Mock guidance"},
            auto_transcribe=True,
        )

    return process


@pytest.fixture
def dossier_ai():
    calls = []
    extract = Mock(return_value=[])

    def respond(request):
        payload = json.loads(request.content)
        system, data = payload["messages"]
        context = json.loads(data["content"])
        if "new_evidence" in context:
            content = context["new_evidence"]["text"]
            calls.append(("extract", content))
            items = extract(content)
            if items is None:
                return httpx.Response(503)
            result = items if isinstance(items, str) else json.dumps({"v": 3, "items": items})
        else:
            assert system["content"] == SUGGEST_REPLY
            calls.append(("reply", context["customer_message"]["text"]))
            result = {
                "kind": "follow_up", "language": "fr", "draft": "Bien reçu.",
                "approved_text_id": None, "supporting_resource_ids": [],
            }
            result = json.dumps(result)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": result}}],
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        yield DeepSeekExtractor(client, model="mock", thinking="enabled"), calls, extract


def mark_dossier_due(sessions, user_id):
    # Keep each test's jobs ahead of any jobs left by the existing reply-only tests.
    with sessions.begin() as db:
        jobs = db.scalars(select(IntelligenceJob).where(
            IntelligenceJob.user_id == user_id, IntelligenceJob.available_at.is_not(None)
        ).order_by(IntelligenceJob.available_at)).all()
        for index, job in enumerate(jobs):
            job.available_at = datetime(2000, 1, 1, tzinfo=UTC) + timedelta(seconds=index)


def city_observation(text):
    return [{
        "type": "fact", "field": "city", "value": text, "q": text,
        "by": "customer", "mode": "asserted", "p": 0.97,
    }]


@pytest.mark.parametrize(
    ("output", "outcome"),
    [
        ("{", "failed"),
        ([{**city_observation("Message 1")[0], "correct": "f999"}], "failed"),
        ([*city_observation("Message 1"), {"type": "unknown"}], "partial_success"),
    ],
)
def test_rejected_extraction_is_terminal_and_reused_without_reply(
    sessions, inbox_factory, dossier_ai, output, outcome,
):
    inbox = inbox_factory()
    conversation_id = inbox.incoming(incoming(1))
    owner = {"user_id": inbox.user.id, "conversation_id": conversation_id}
    provider, calls, extract = dossier_ai
    extract.return_value = output
    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    inbox.ready_at_past(conversation_id)
    assert process_next_preparation(sessions, provider, Mock(spec=MediaStorage), {}, auto_transcribe=True)

    assert read_fiche(sessions, **owner).extraction_outcome == outcome
    assert calls == [("extract", "Message 1")]
    with sessions() as db:
        job = db.scalar(select(IntelligenceJob).where(IntelligenceJob.user_id == inbox.user.id))
        assert (job.last_error, job.available_at, job.attempts) == (outcome, None, 1)
        assert db.get(ReplyPreparation, (inbox.user.id, conversation_id)).status == "failed"
        assert not db.scalar(select(Message.id).where(Message.direction == "outbound"))


def test_late_meta_voice_replay_and_manual_transcript_require_explicit_extraction(
    sessions, inbox_factory, dossier_ai,
):
    inbox = inbox_factory()
    voice = incoming(1, voice=True)
    voice["timestamp"] = str(int((datetime.now(UTC) - timedelta(days=2)).timestamp()))
    conversation_id = inbox.incoming(voice, voice)
    owner = {"user_id": inbox.user.id, "conversation_id": conversation_id}
    provider, calls, extract = dossier_ai
    extract.side_effect = city_observation
    with sessions.begin() as db:
        message = db.scalars(select(Message).where(Message.user_id == inbox.user.id)).one()
        attachment_id = db.scalar(select(MessageAttachment.id).where(MessageAttachment.message_id == message.id))
        message_id = message.id
        assert message.is_historical
        save_manual_transcript(
            db, user_id=inbox.user.id, attachment_id=attachment_id,
            result=TranscriptionResult(text="Fès", language="fr", processing_duration_seconds=1),
        )
    assert not process_next_intelligence(sessions, provider)
    with sessions.begin() as db:
        # A pre-patch worker could already have queued this recovered transcript.
        db.add(IntelligenceJob(message_id=message_id, **owner, available_at=func.clock_timestamp()))
    assert process_next_intelligence(sessions, provider)
    store = PersistentConversationAnalysis(sessions, **owner)
    with pytest.raises(LookupError):
        analyze_message(store, message_id, provider)
    assert not calls
    assert analyze_message(store, message_id, provider, intent="authorized_history").processing_outcome == "succeeded"
    assert analyze_message(store, message_id, provider, intent="authorized_history").reused_receipt
    assert calls == [("extract", "Fès")]
    with sessions() as db:
        legacy_job = db.get(IntelligenceJob, message_id)
        assert legacy_job.available_at is None and legacy_job.attempts == 0
        assert db.get(ReplyPreparation, (inbox.user.id, conversation_id)) is None


def test_dossier_processes_duplicate_deliveries_once_after_a_manual_reply(
    sessions, inbox_factory, dossier_ai
):
    inbox = inbox_factory(enabled=False)
    first, second = incoming(1), incoming(2)
    now = int(datetime.now(UTC).timestamp())
    first["timestamp"], second["timestamp"] = str(now - 2), str(now - 1)
    first["text"]["body"] = "Fès"
    conversation_id = inbox.incoming(first, second)
    inbox.incoming(first, second)
    owner = {"user_id": inbox.user.id, "conversation_id": conversation_id}
    provider, calls, extract = dossier_ai
    extract.side_effect = lambda value: city_observation(value) if value == "Fès" else []

    client = Mock(spec=WhatsAppCloudClient)
    client.send_text.return_value = "mock-dossier-manual-reply"
    settings = Mock(
        spec=WhatsAppSettings, waba_id=inbox.waba_id, phone_number_id=inbox.phone_id,
        authorized_recipient=first["from"],
    )
    with sessions() as db:
        send_text(db, client, settings, **owner, key=uuid4(), content="Bien reçu.")
        assert db.get(ReplyPreparation, (inbox.user.id, conversation_id)) is None
    assert read_fiche(sessions, **owner).revision == 0
    assert calls == []

    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    assert process_next_intelligence(sessions, provider)

    fiche = read_fiche(sessions, **owner)
    city = next(field for field in fiche.profile if field.field == "city")
    assert fiche.revision == 2 and city.value == "Fès" and city.evidence.speaker == "customer"
    assert calls == [("extract", "Fès"), ("extract", "Message 2")]
    with sessions() as db:
        assert [row.available_at for row in db.scalars(
            select(IntelligenceJob).where(IntelligenceJob.user_id == inbox.user.id)
        )] == [None, None]


def test_concurrent_dossier_and_reply_workers_share_the_same_v3_calls(
    sessions, inbox_factory, dossier_ai
):
    inbox = inbox_factory()
    conversation_id = inbox.incoming(incoming(1), incoming(2))
    inbox.ready_at_past(conversation_id)
    mark_dossier_due(sessions, inbox.user.id)
    provider, calls, extract = dossier_ai
    entered, release = Event(), Event()

    def pause_first(text):
        if text == "Message 1":
            entered.set()
            assert release.wait(timeout=10)
        return []

    def reply():
        return process_next_preparation(
            sessions, provider, Mock(spec=MediaStorage), {}, auto_transcribe=False
        )

    extract.side_effect = pause_first
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(process_next_intelligence, sessions, provider)
        try:
            assert entered.wait(timeout=10)
            assert not process_next_intelligence(sessions, provider)
            assert reply()
            assert inbox.read(conversation_id).status == "queued"
            assert calls == [("extract", "Message 1")]
            with sessions() as db:
                job = db.get(ReplyPreparation, (inbox.user.id, conversation_id))
                assert job.attempts == 0
        finally:
            release.set()
        assert first.result(timeout=10)

    inbox.ready_at_past(conversation_id)
    assert reply()
    assert inbox.read(conversation_id).status == "ready"
    assert process_next_intelligence(sessions, provider)  # Reuses Message 2's committed receipt.
    assert calls == [("extract", "Message 1"), ("extract", "Message 2"), ("reply", "Message 2")]


def test_completed_and_revised_manual_voice_preserve_manual_override(
    sessions, inbox_factory, dossier_ai
):
    inbox = inbox_factory(enabled=False)
    conversation_id = inbox.incoming(incoming(1, voice=True))
    owner = {"user_id": inbox.user.id, "conversation_id": conversation_id}
    provider, calls, extract = dossier_ai
    extract.side_effect = city_observation
    with sessions.begin() as db:
        attachment = db.scalar(select(MessageAttachment).where(
            MessageAttachment.user_id == inbox.user.id
        ))
        attachment_id, message_id = attachment.id, attachment.message_id
        assert db.get(IntelligenceJob, message_id) is None

    def complete(text):
        with sessions.begin() as db:
            save_manual_transcript(
                db, user_id=inbox.user.id, attachment_id=attachment_id,
                result=TranscriptionResult(text=text, language="fr", processing_duration_seconds=1),
            )

    with sessions.begin() as db:
        token = uuid4()
        transcription = MessageTranscription(
            user_id=inbox.user.id, message_id=message_id, attachment_id=attachment_id,
            model_name="fixture", status="processing", claim_token=token,
        )
        db.add(transcription)
        db.flush()
        claim = TranscriptionClaim(transcription.id, inbox.user.id, attachment_id, token)
    with sessions() as db:
        _finish_claim(
            db, claim, TranscriptionResult(text="Fès", language="fr", processing_duration_seconds=1)
        )
    complete("Fès")
    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    fiche = read_fiche(sessions, **owner)
    city = next(field for field in fiche.profile if field.field == "city")
    assert city.evidence.part == "voice_transcript" and city.evidence.revision == 1
    edit_field(
        sessions, **owner, field_id=city.id,
        request=EditFicheField(action="set", expected_revision=fiche.revision, value="Rabat"),
    )

    complete("Salé")
    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    reloaded = read_fiche(sessions, **owner)
    city = next(field for field in reloaded.profile if field.field == "city")
    assert city.value == "Rabat" and city.locked
    assert city.intelligence.value == "Salé" and city.intelligence.evidence.revision == 2
    assert any(change.fact.value == "Fès" and change.status == "historical"
               for change in reloaded.history if change.fact)
    assert calls == [("extract", "Fès"), ("extract", "Salé")]

    extract.side_effect = None
    extract.return_value = "{"
    complete("Casablanca")
    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    engine = sessions.kw["bind"]
    # This fixture owns a private Unix-socket cluster; restart with its saved listen options.
    data = Path(engine.url.query["host"]) / "data"
    subprocess.run(["pg_ctl", "-D", data, "-w", "-m", "fast", "restart"], check=True)
    restarted = read_fiche(sessionmaker(bind=engine), **owner)
    city = next(field for field in restarted.profile if field.field == "city")
    assert city.value == "Rabat" and city.intelligence.value == "Salé"
    assert restarted.extraction_outcome == "failed"
    assert calls[-1] == ("extract", "Casablanca")


def test_failed_and_interrupted_dossier_jobs_recover_without_reextracting_clean_receipts(
    sessions, inbox_factory, dossier_ai
):
    inbox = inbox_factory(enabled=False)
    conversation_id = inbox.incoming(incoming(1))
    owner = {"user_id": inbox.user.id, "conversation_id": conversation_id}
    provider, calls, extract = dossier_ai
    extract.side_effect = [None, []]
    mark_dossier_due(sessions, inbox.user.id)

    assert process_next_intelligence(sessions, provider)
    assert read_fiche(sessions, **owner).revision == 0
    with sessions.begin() as db:
        job = db.scalar(select(IntelligenceJob).where(IntelligenceJob.user_id == inbox.user.id))
        assert job.last_error == "TransientExtractionError" and job.attempts == 1
        # Simulate a crash after taking the next lease.
        job.claim_token = uuid4()
        job.attempts += 1
    mark_dossier_due(sessions, inbox.user.id)
    assert process_next_intelligence(sessions, provider)
    assert read_fiche(sessions, **owner).revision == 1

    with sessions.begin() as db:
        job = db.scalar(select(IntelligenceJob).where(IntelligenceJob.user_id == inbox.user.id))
        # Simulate commit of the receipt immediately before the job acknowledgement was lost.
        job.claim_token = uuid4()
        job.attempts = MAX_ATTEMPTS
        job.available_at = datetime(2000, 1, 1, tzinfo=UTC)
    assert process_next_intelligence(sessions, provider)
    assert read_fiche(sessions, **owner).revision == 1
    with sessions() as db:
        job = db.scalar(select(IntelligenceJob).where(IntelligenceJob.user_id == inbox.user.id))
        assert job.last_error is job.available_at is None
    assert calls == [("extract", "Message 1"), ("extract", "Message 1")]


def test_fiche_notification_is_commit_scoped_and_revision_reads_survive_missed_events(
    sessions, inbox_factory, dossier_ai
):
    inbox = inbox_factory(enabled=False)
    conversation_id = inbox.incoming(incoming(1), incoming(2))
    url = sessions.kw["bind"].url
    connection_args = url.translate_connect_args(username="user", database="dbname")
    connection_args.update(url.query)
    mark_dossier_due(sessions, inbox.user.id)
    provider, _, _ = dossier_ai
    with psycopg.connect(**connection_args, autocommit=True) as listener:
        listener.execute("LISTEN bi3li_fiche")
        with sessions() as db:
            notify_fiche(db, inbox.user.id, conversation_id, 99)
            db.rollback()
        assert not list(listener.notifies(timeout=0.1))

        assert process_next_intelligence(sessions, provider)
        notification, = list(listener.notifies(timeout=2, stop_after=1))
        assert notification.channel == FICHE_CHANNEL
        assert notification.payload == f"{inbox.user.id}:{conversation_id}:1"

    assert process_next_intelligence(sessions, provider)  # No subscriber observed this commit.
    fiche = read_fiche(sessions, user_id=inbox.user.id, conversation_id=conversation_id)
    assert fiche.revision == 2


def test_rapid_messages_and_webhook_replay_prepare_one_reply(sessions, inbox_factory, run, ai):
    inbox = inbox_factory()
    with sessions.begin() as db:
        resource = Resource(user_id=inbox.user.id, title="Dimensions", category="Brochure")
        db.add(resource)
        db.flush()
        resource_id = resource.id
        db.add(
            ResourceItem(
                user_id=inbox.user.id,
                resource_id=resource_id,
                kind="text",
                language="fr",
                visibility="customer_facing",
                position=0,
                text="Dimensions du véhicule",
            )
        )
    first, second = incoming(1), incoming(2)
    conversation = inbox.incoming(first, second)
    inbox.incoming(first, second)
    assert inbox.read(conversation).generation == "2"
    assert not run()
    inbox.ready_at_past(conversation)

    assert run()
    assert not run()

    prepared = inbox.read(conversation)
    assert (prepared.status, prepared.generation, prepared.read_version) == ("ready", "2", 2)
    assert prepared.suggestion.suggested_reply == "Message 2"
    assert prepared.suggestion.supporting_resource_ids == [resource_id]
    assert [kind for kind, _ in ai[1]] == [PROMPT, PROMPT, SUGGEST_REPLY]
    assert ai[1][-1][1]["earlier_turns"][0]["text"] == "Message 1"


def test_long_burst_keeps_every_turn_in_reply_context(inbox_factory, run, ai):
    inbox = inbox_factory()
    messages = [incoming(index) for index in range(15)]
    critical = "Dimensions requises : " + "x" * 810 + " et hayon accessible."
    messages[5]["text"]["body"] = critical
    conversation = inbox.incoming(*messages)
    inbox.ready_at_past(conversation)

    assert run()

    assert inbox.read(conversation).status == "ready"
    assert sum(kind == PROMPT for kind, _ in ai[1]) == len(messages)
    requests = [context for kind, context in ai[1] if kind == SUGGEST_REPLY]
    assert len(requests) == 1
    assert [turn["text"] for turn in requests[0]["earlier_turns"]] == [
        message["text"]["body"] for message in messages[:-1]
    ]
    assert requests[0]["earlier_turns"][5]["text"] == critical


@pytest.mark.parametrize(("count", "length"), [(33, 0), (28, 600), (1, 8_001)])
def test_oversized_burst_hands_off_without_silent_truncation(inbox_factory, run, ai, count, length):
    inbox = inbox_factory()
    messages = [incoming(index) for index in range(count)]
    for message in messages:
        message["text"]["body"] += "x" * length
    conversation = inbox.incoming(*messages)
    inbox.ready_at_past(conversation)

    assert run()

    reply = inbox.read(conversation).suggestion
    assert reply.human_assistance_required
    assert reply.suggested_reply is None
    assert not ai[1]


@pytest.mark.parametrize("action", ["manual_send", "disable"])
def test_manual_generation_and_invalidation_while_preparing(
    sessions, inbox_factory, run, ai, action
):
    inbox = inbox_factory()
    inbound = incoming(1)
    inbound["timestamp"] = str(int(datetime.now(UTC).timestamp()) - 1)
    conversation = inbox.incoming(inbound)
    inbox.ready_at_past(conversation)
    entered, release = Event(), Event()
    respond = ai[2].side_effect

    def complete(context):
        if not entered.is_set():
            entered.set()
            assert release.wait(timeout=10)
        return respond(context)

    ai[2].side_effect = complete
    with ThreadPoolExecutor(max_workers=1) as worker:
        attempt = worker.submit(run)
        try:
            assert entered.wait(timeout=10)
            processing = inbox.read(conversation)
            assert processing.status == "processing"
            manual = suggest_reply(
                sessions,
                ai[0],
                Mock(spec=MediaStorage),
                {"sales_playbook": "Mock guidance"},
                user_id=inbox.user.id,
                conversation_id=conversation,
                message_id=processing.message_id,
            )
            assert manual.suggested_reply == "Message 1"
            if action == "disable":
                with sessions.begin() as db:
                    set_preparation_enabled(db, inbox.user.id, False)
            else:
                client = Mock(spec=WhatsAppCloudClient)
                client.send_text.return_value = "mock-provider-message-id"
                settings = Mock(
                    spec=WhatsAppSettings,
                    waba_id=inbox.waba_id,
                    phone_number_id=inbox.phone_id,
                    authorized_recipient=inbound["from"],
                )
                with sessions() as db:
                    sent, created = send_text(
                        db,
                        client,
                        settings,
                        user_id=inbox.user.id,
                        conversation_id=conversation,
                        key=uuid4(),
                        content="Manual edited reply",
                    )
                assert created and sent.status == "sent"
                client.send_text.assert_called_once()
        finally:
            release.set()
        assert attempt.result(timeout=10)
    assert inbox.read(conversation).status == "idle"
    assert not run()
    assert [kind for kind, _ in ai[1]] == [PROMPT, SUGGEST_REPLY, SUGGEST_REPLY]


def test_waits_for_delayed_transcription_then_uses_it(sessions, inbox_factory, run, ai):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1, voice=True), incoming(2))
    inbox.ready_at_past(conversation)
    assert run()
    assert inbox.read(conversation).status == "waiting_transcription"
    assert not ai[1]

    with sessions.begin() as db:
        assert db.get(ConversationAssistance, (inbox.user.id, conversation)) is None
        attachment = db.scalar(
            select(MessageAttachment).where(MessageAttachment.user_id == inbox.user.id)
        )
        attachment.download_after = None
        transcription = MessageTranscription(
            user_id=inbox.user.id,
            message_id=attachment.message_id,
            attachment_id=attachment.id,
            status="processing",
            model_name="mock",
            claim_token=uuid4(),
        )
        db.add(transcription)
        db.flush()
        claim = TranscriptionClaim(
            transcription.id, inbox.user.id, attachment.id, transcription.claim_token
        )
    inbox.ready_at_past(conversation)
    assert run()
    assert not ai[1]

    with sessions() as db:
        _finish_claim(
            db,
            claim,
            TranscriptionResult(
                text="Besoin d'un utilitaire",
                language="fr",
                processing_duration_seconds=1,
            ),
        )
    inbox.ready_at_past(conversation)
    assert run()
    assert inbox.read(conversation).status == "ready"
    assert ai[1][0][1]["new_evidence"]["source_part"] == "voice_transcript"
    assert ai[1][-1][1]["earlier_turns"][0]["text"] == "Besoin d'un utilitaire"


def test_concurrent_conversations_and_new_inbound_fence_old_result(inbox_factory, run, ai):
    first, second = inbox_factory(), inbox_factory()
    first_thread = first.incoming(incoming(1))
    first.ready_at_past(first_thread)
    entered, release = Event(), Event()
    respond = ai[2].side_effect

    def complete(context):
        if context["customer_message"]["text"] == "Message 1":
            entered.set()
            assert release.wait(timeout=10)
        return respond(context)

    ai[2].side_effect = complete
    with ThreadPoolExecutor(max_workers=1) as worker:
        attempt = worker.submit(run)
        try:
            assert entered.wait(timeout=10)
            assert first.read(first_thread).status == "processing"
            assert not run()  # An active lease is not claimable by the second worker.
            second_thread = second.incoming(incoming(2))
            second.ready_at_past(second_thread)
            assert run()
            assert second.read(second_thread).status == "ready"
            first.incoming(incoming(3))
            first.ready_at_past(first_thread)
            assert not run()  # Even the new generation waits for this conversation's lease.
            assert first.read(first_thread).suggestion is None
        finally:
            release.set()
        assert attempt.result(timeout=10)

    assert first.read(first_thread).status == "queued"
    assert run()
    assert first.read(first_thread).suggestion.suggested_reply == "Message 3"
    assert [context["new_evidence"]["text"] for kind, context in ai[1] if kind == PROMPT] == [
        "Message 1",
        "Message 2",
        "Message 3",
    ]


def test_worker_restart_and_retries_reuse_intelligence(sessions, inbox_factory, run, ai):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1))
    inbox.ready_at_past(conversation)
    with sessions.begin() as db:
        assert _claim(db, auto_transcribe=True)[1] is not None
    inbox.ready_at_past(conversation, expired=True)

    respond = ai[2].side_effect
    ai[2].side_effect = [
        httpx.ReadTimeout("mock outage"),
        respond({"customer_message": {"text": "Recovered"}, "resources": []}),
    ]
    assert run()
    assert inbox.read(conversation).status == "queued"
    assert not run()
    inbox.ready_at_past(conversation)
    assert run()
    assert inbox.read(conversation).suggestion.suggested_reply == "Recovered"
    assert [kind for kind, _ in ai[1]] == [PROMPT, SUGGEST_REPLY, SUGGEST_REPLY]


def test_expired_worker_cannot_replace_the_replacement_workers_result(inbox_factory, run, ai):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1))
    inbox.ready_at_past(conversation)
    entered, release = Event(), Event()

    def completion(draft):
        return {
            "kind": "follow_up",
            "language": "fr",
            "draft": draft,
            "approved_text_id": None,
            "supporting_resource_ids": [],
        }

    def delayed(_context):
        entered.set()
        assert release.wait(timeout=10)
        return completion("Expired result")

    ai[2].side_effect = delayed
    with ThreadPoolExecutor(max_workers=1) as worker:
        old = worker.submit(run)
        try:
            assert entered.wait(timeout=10)
            inbox.ready_at_past(conversation, expired=True)
            ai[2].side_effect = lambda _: completion("Current result")
            assert run()
            assert inbox.read(conversation).suggestion.suggested_reply == "Current result"
        finally:
            release.set()
        assert old.result(timeout=10)
    assert inbox.read(conversation).suggestion.suggested_reply == "Current result"


def test_toggle_and_owner_isolation(sessions, inbox_factory, run):
    owner, other = inbox_factory(enabled=False), inbox_factory()
    conversation = owner.incoming(incoming(1))
    assert owner.read(conversation).status == "idle"
    assert not run()
    with pytest.raises(HTTPException) as denied:
        other.read(conversation)
    assert denied.value.status_code == 404

    with sessions.begin() as db:
        set_preparation_enabled(db, owner.user.id, True)
    assert not run()  # Opt-in does not backfill history.
    owner.incoming(incoming(2))
    owner.ready_at_past(conversation)
    assert run()
    with pytest.raises(HTTPException) as denied:
        other.read(conversation)
    assert denied.value.status_code == 404

    with sessions.begin() as db:
        set_preparation_enabled(db, owner.user.id, False)
    assert owner.read(conversation).status == "idle"
    assert not run()


def test_outbound_reply_hides_prepared_result(sessions, inbox_factory, run):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1))
    inbox.ready_at_past(conversation)
    assert run()
    with sessions.begin() as db:
        db.add(
            Message(
                user_id=inbox.user.id,
                conversation_id=conversation,
                direction="outbound",
                message_type="text",
                content="Already handled",
                status="sent",
                message_timestamp=func.clock_timestamp(),
            )
        )
    assert inbox.read(conversation).status == "idle"


def test_failed_voice_recommends_human_assistance_without_ai(sessions, inbox_factory, run, ai):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1, voice=True))
    with sessions.begin() as db:
        attachment = db.scalar(
            select(MessageAttachment).where(MessageAttachment.user_id == inbox.user.id)
        )
        attachment.download_after = None  # The download exhausted its own retry budget.
    inbox.ready_at_past(conversation)

    assert run()

    reply = inbox.read(conversation)
    assert reply.status == "ready"
    assert reply.message_id is not None
    assert reply.suggestion.human_assistance_required
    assert reply.suggestion.suggested_reply is None
    assert not ai[1]


def test_provider_failures_stop_after_three_attempts(inbox_factory, run, ai):
    inbox = inbox_factory()
    conversation = inbox.incoming(incoming(1))
    ai[2].side_effect = httpx.ReadTimeout("mock outage")
    for _ in range(3):
        inbox.ready_at_past(conversation)
        assert run()

    assert inbox.read(conversation).status == "failed"
    assert not run()
    assert [kind for kind, _ in ai[1]] == [PROMPT, SUGGEST_REPLY, SUGGEST_REPLY, SUGGEST_REPLY]
