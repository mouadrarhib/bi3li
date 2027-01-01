"""Frozen batch regressions: recorded extraction, simulated dispatch, disposable PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median, quantiles
from threading import Barrier, Event, Lock
from time import perf_counter
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import sessionmaker

from app.ai_admin import service as ai_service
from app.ai_admin.models import AIAccountPolicy, AIAttempt, AIPolicy, AIPrice
from app.ai_admin.router import provider_settings
from app.ai_admin.service import Accounting
from app.assistance.models import ConversationAssistance
from app.auth.dependencies import get_auth_settings, get_current_user
from app.auth.models import User, UserSession
from app.auth.schemas import UserProfile
from app.auth.security import generate_session_token, hash_session_token
from app.contacts.models import Contact
from app.conversations import service as conversation_service
from app.conversations.models import Conversation, Message
from app.conversations.service import send_text
from app.core.config import AuthSettings, DeepSeekSettings, WhatsAppSettings
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import PROMPT, DeepSeekExtractor
from app.db.session import get_db
from app.main import app
from app.reply_suggestions import (
    automatic_queries,
    batch_queries,
    batch_service,
    batch_worker,
    queries,
)
from app.reply_suggestions.batch_models import ReplyBatchItem
from app.reply_suggestions.batch_worker import process_next_batch
from app.reply_suggestions.models import ReplyPreparation
from app.reply_suggestions.preparation import process_next_preparation
from app.reply_suggestions.prompts import AUTOMATIC_REPLY, SUGGEST_REPLY
from app.reply_suggestions.router import automatic_transport_settings
from app.resource_library.models import Resource, ResourceItem
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.gowa_client import GoWAClient, provider_message_id, send_message_id
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaStorage
from app.whatsapp.models import GoWAAlias, WhatsAppAccount

TARGET = "12025550103"
ADDRESS = "Notre showroom est au 10 rue Exemple."
URL = "/api/v1/account/reply-batches"
PRODUCTION = "/api/v1/account/automatic-sending/production"
PRODUCTION_KEY = "p" * 32  # Synthetic credential; used only by MockTransport.
CAPTURE = json.loads((
    Path(__file__).parents[1] / "unit/customer_intelligence/fixtures/deepseek_local_references.json"
).read_text())["information"]


class Lab:
    def __init__(self, sessions, tmp_path):
        self.sessions = sessions
        self.owner, self.other, self.meta_id, self.gowa_id, self.item_id = [uuid4() for _ in range(5)]
        self.current_owner = self.owner
        self.storage = MediaStorage(tmp_path)
        self.settings = DeepSeekSettings(_env_file=None, enabled=True, api_key="test-only", model="mock")
        self.meta = WhatsAppSettings(
            _env_file=None, access_token="x" * 32, app_secret="y" * 32, verify_token="z" * 32,
            waba_id="123", phone_number_id="456", authorized_recipient=TARGET,
            auto_send_test_recipient=TARGET, outbound_enabled=True, display_number="12025550102",
            api_version="v22.0",
        )
        self.gowa = GoWASettings(
            _env_file=None, enabled=True, outbound_enabled=True, automatic_enabled=True,
            devices={"lab": {"api_key": "a" * 32, "webhook_secret": "b" * 32,
                             "authorized_recipient": TARGET, "auto_send_test_recipient": TARGET}},
        )
        self.calls = []
        self.sends = []
        self.production_destinations = []
        self.before_reply = lambda: None
        self.before_send = lambda: None
        self.before_completion = lambda: None
        self.now = lambda: datetime.now(UTC)
        self.lock = Lock()
        self.concurrent_replies = self.peak_replies = 0
        self.next_phone = 0
        with sessions.begin() as db:
            for owner in (self.owner, self.other):
                db.add(User(id=owner, email=f"{owner}@example.test", full_name="Lab", hashed_password="!"))
            db.flush()
            db.add_all([
                WhatsAppAccount(id=self.meta_id, user_id=self.owner,
                                phone_number_id="456", waba_id="123", phone_number="12025550102"),
                WhatsAppAccount(id=self.gowa_id, user_id=self.owner, provider="gowa", phone_number_id="gowa:lab",
                                waba_id="", gowa_jid="12025550101@s.whatsapp.net", phone_number="12025550101"),
            ])
            gate = db.get(AIPolicy, 1)
            gate.enabled = True
            gate.daily_limit = gate.monthly_limit = 10**12
            db.add(AIPrice(id=1, model="mock", cached_input=1, uncached_input=100, output=100))
            resource = Resource(user_id=self.owner, title="Adresse du showroom", category="Information")
            db.add(resource)
            db.flush()
            db.add(ResourceItem(
                id=self.item_id, user_id=self.owner, resource_id=resource.id, kind="text", position=0,
                language="fr", text=ADDRESS, visibility="customer_facing", automatic_use="information",
            ))

    def user(self):
        with self.sessions() as db:
            return UserProfile.model_validate(db.get(User, self.current_owner), from_attributes=True)

    def create(
        self, db, *, provider="meta", phone=None, historical=False, outbound=None, age=15, greeting=False,
    ):
        self.next_phone += 1
        address = phone or f"1202556{self.next_phone:04}"
        contact = Contact(
            user_id=self.owner, whatsapp_id=address if provider == "meta" else f"{address}@s.whatsapp.net",
            phone_number=address, profile_name=f"Client {address[-5:]}",
        )
        db.add(contact)
        db.flush()
        happened = self.now() - timedelta(minutes=age)
        conversation = Conversation(
            user_id=self.owner, contact_id=contact.id, last_message_at=happened, read_version=1,
            whatsapp_account_id=self.meta_id if provider == "meta" else self.gowa_id,
        )
        db.add(conversation)
        db.flush()
        source = Message(
            user_id=self.owner, conversation_id=conversation.id, direction="inbound", message_type="text",
            content=CAPTURE[0 if greeting else 1]["message"]["text"], status="received",
            created_at=happened, message_timestamp=happened,
            provider_metadata={"history_recovered": True} if historical else None,
        )
        db.add(source)
        if outbound:
            db.add(Message(
                user_id=self.owner, conversation_id=conversation.id, direction="outbound", message_type="text",
                content="Réponse manuelle", status=outbound, message_timestamp=happened + timedelta(seconds=1),
            ))
        db.flush()
        return conversation.id, source.id

    def respond(self, request):
        self.before_completion()
        system, data = json.loads(request.content)["messages"]
        context = json.loads(data["content"])
        if system["content"] == PROMPT:
            self.calls.append("extract")
            source = context["new_evidence"]
            recorded = next(capture for capture in CAPTURE if capture["message"]["text"] == source["text"])
            # Rebind the recorded message identity to the isolated inbox. Keep the captured operations.
            raw = recorded["raw"].replace(recorded["message"]["source_message_id"], source["source_message_id"])
        else:
            with self.lock:
                self.calls.append("reply")
                self.concurrent_replies += 1
                self.peak_replies = max(self.peak_replies, self.concurrent_replies)
            try:
                self.before_reply()
            finally:
                with self.lock:
                    self.concurrent_replies -= 1
            if system["content"] == SUGGEST_REPLY:
                raw = json.dumps({"kind": "follow_up", "language": "fr", "draft": "Bien reçu.",
                                  "approved_text_id": None, "supporting_resource_ids": []})
            else:
                assert system["content"] == AUTOMATIC_REPLY
                raw = json.dumps({
                    "decision": "send_approved_item",
                    "action": {"item_id": str(self.item_id), "use": "information", "language": "fr",
                               "vehicle_id": None},
                })
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": raw}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 100, "prompt_cache_hit_tokens": 0},
        })

    def dispatch(self, request):
        payload = json.loads(request.content) if request.method == "POST" else {}
        if request.url.path == "/devices/lab/status":
            return httpx.Response(200, json={
                "code": "SUCCESS", "results": {"device_id": "lab", "jid": "12025550101@s.whatsapp.net",
                                              "is_connected": True, "is_logged_in": True},
            })
        self.before_send()
        if request.url.path == "/send/message":
            if self.production_destinations:
                assert request.headers["Authorization"] == f"Bearer {PRODUCTION_KEY}"
                assert payload["phone"] in self.production_destinations
            else:
                assert payload["phone"] == TARGET
            self.sends.append(("gowa", payload["message"]))
            return httpx.Response(200, json={"code": "SUCCESS", "results": {
                "message_id": send_message_id("12025550101@s.whatsapp.net", UUID(request.headers["Idempotency-Key"])),
            }})
        assert payload["to"] == TARGET
        self.sends.append(("meta", payload["text"]["body"]))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{uuid4().hex}"}]})

    def run(self):
        return process_next_batch(
            self.sessions, self.extractor, self.storage, {}, transport=(self.meta, self.whatsapp),
        )

    def preview(self, mode="draft", *, cursor=None):
        response = self.client.post(f"{URL}/preview", json={"mode": mode, "cursor": cursor})
        assert response.status_code == 200, response.text
        return response.json()

    def stop(self, batch, interruption):
        path = (f"{URL}/{batch['id']}/cancel" if interruption == "cancel"
                else "/api/v1/account/automatic-sending/stop")
        assert self.client.post(path).status_code == 200

    def approve(self, preview):
        response = self.client.post(f"{URL}/{preview['id']}/approve", json={
            "mode": preview["mode"], "authorized": True,
        })
        assert response.status_code == 200, response.text
        return response.json()

    def status(self, batch):
        response = self.client.get(f"{URL}/{batch['id']}")
        assert response.status_code == 200, response.text
        return response.json()

    def activate(self, provider):
        with self.sessions.begin() as db:
            db.get(User, self.owner).auto_prepare_replies = True
        query = f"?account_id={self.gowa_id}" if provider == "gowa" else ""
        response = self.client.patch(f"/api/v1/account/automatic-sending{query}", json={"enabled": True})
        assert response.status_code == 200 and response.json()["enabled"]


@pytest.fixture
def lab(postgres_at, tmp_path):
    with postgres_at() as (engine, _):
        fixture = Lab(sessionmaker(bind=engine), tmp_path)

        def session():
            with fixture.sessions() as db:
                yield db

        with (
            patch.dict(app.dependency_overrides, {
                get_current_user: fixture.user, get_db: session,
                provider_settings: lambda: fixture.settings, automatic_transport_settings: lambda: fixture.meta,
            }),
            patch("app.whatsapp.automatic_target.GoWASettings", return_value=fixture.gowa),
            patch("app.conversations.service.GoWASettings", return_value=fixture.gowa),
            patch("app.conversations.service.GoWAClient", side_effect=lambda *args, **kwargs:
                  GoWAClient(*args, **kwargs, transport=httpx.MockTransport(fixture.dispatch))),
            httpx.Client(transport=httpx.MockTransport(fixture.respond), trust_env=False) as client,
            WhatsAppCloudClient(fixture.meta, transport=httpx.MockTransport(fixture.dispatch)) as whatsapp,
        ):
            fixture.client = TestClient(app)
            fixture.whatsapp = whatsapp
            fixture.extractor = DeepSeekExtractor(client, model="mock", extraction_version=2,
                                                   accounting=Accounting(fixture.sessions))
            yield fixture


def test_150_draft_conversations_resume_reuse_extraction_and_exclude_ineligible(lab):
    with lab.sessions.begin() as db:
        targets = [lab.create(db, provider="meta" if index % 2 == 0 else "gowa", greeting=True)
                   for index in range(150)]
        lab.create(db, historical=True)
        lab.create(db, outbound="delivered")
        lab.create(db, outbound="pending")
        for _ in range(147):
            lab.create(db, outbound="delivered")
        older, _ = lab.create(db, greeting=True, age=120)
    for conversation, source in targets[:15]:
        store = PersistentConversationAnalysis(lab.sessions, user_id=lab.owner, conversation_id=conversation)
        assert analyze_message(store, source, lab.extractor).processing_outcome == "succeeded"
    lab.calls.clear()

    start = perf_counter()
    preview = lab.preview()
    preview_time = perf_counter() - start
    assert preview["estimated_cost"] > 0
    assert {row["reason"] for row in preview["conversations"]} == {
        None, "history", "already_answered", "unresolved_send",
    }
    assert sum(row["status"] == "eligible" for row in preview["conversations"]) == 150
    assert len(preview["conversations"]) == 300 and preview["next_cursor"]
    assert all(row["conversation_id"] != str(older) for row in preview["conversations"])
    assert lab.client.post(f"{URL}/{preview['id']}/approve", json={
        "mode": "draft", "authorized": 1,
    }).status_code == 422
    assert not lab.run() and not lab.calls and not lab.sends
    lab.approve(preview)
    lab.approve(preview)
    with lab.sessions.begin() as db:
        _, interrupted = batch_queries.claim_next(db)
        db.get(ReplyBatchItem, (interrupted.batch_id, interrupted.conversation_id)).lease_until = (
            datetime.now(UTC) - timedelta(seconds=1)
        )

    timings = []
    completions = []
    first_pair = Barrier(2, timeout=10)

    def overlap_first_replies():
        with lab.lock:
            waiting = lab.calls.count("reply") <= 2
        if waiting:
            first_pair.wait()

    lab.before_reply = overlap_first_replies

    def drain():
        misses = 0
        while misses < 40:
            started = perf_counter()
            if not lab.run():
                misses += 1
                Event().wait(0.025)
                continue
            finished = perf_counter()
            timings.append(finished - started)
            completions.append(finished)
            misses = 0

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: drain(), range(2)))
    drain()
    elapsed = max(completions) - start
    result = lab.status(preview)
    assert result["status"] == "completed"
    assert sum(row["status"] == "prepared" for row in result["conversations"]) == 150
    assert lab.calls.count("extract") == 135 and lab.calls.count("reply") == 150
    assert not lab.sends and lab.peak_replies == 2
    assert not lab.run()
    with lab.sessions() as db:
        assert db.scalar(select(func.count()).select_from(IntelligenceEntry)) == 150
        assert db.scalar(select(func.sum(AIAttempt.booked))) <= result["estimated_cost"]
    convo, _ = targets[0]
    prepared = lab.client.get(f"/api/v1/conversations/{convo}/prepared-reply").json()
    assert prepared["suggestion"]["suggested_reply"] == "Bien reçu."
    first_page = lab.preview()
    assert all(row["status"] == "excluded" for row in first_page["conversations"])
    cursor = first_page["next_cursor"]
    assert lab.client.post(f"{URL}/preview", json={"mode": "send", "cursor": cursor}).status_code == 422
    older_preview = lab.preview(cursor=cursor)
    assert older_preview["next_cursor"] is None
    assert [(row["conversation_id"], row["status"]) for row in older_preview["conversations"]] == [
        (str(older), "eligible"),
    ]
    lab.approve(older_preview)
    assert lab.run() and not lab.run()
    assert lab.status(older_preview)["conversations"][0]["status"] == "prepared"
    print(f"batch150 preview={preview_time:.3f}s drain={elapsed:.3f}s "
          f"item_p50={median(timings):.3f}s item_p95={quantiles(timings, n=20)[18]:.3f}s "
          f"peak_reply_concurrency={lab.peak_replies}")


@pytest.mark.parametrize("provider", ["meta", "gowa"])
def test_approved_live_message_before_activation_sends_once_after_restart(lab, provider):
    with lab.sessions.begin() as db:
        lab.create(db, provider=provider, phone=TARGET)
        lab.create(db, provider=provider, historical=True)
        lab.create(db, provider=provider)
    lab.activate(provider)
    preview = lab.preview("send")
    assert sum(row["status"] == "eligible" for row in preview["conversations"]) == 1
    assert not lab.run() and not lab.sends
    lab.approve(preview)
    with (
        patch.object(batch_worker, "_finish_send", side_effect=RuntimeError("simulated worker exit")),
        pytest.raises(RuntimeError, match="simulated worker exit"),
    ):
        lab.run()
    assert lab.sends == [(provider, ADDRESS)]
    with lab.sessions.begin() as db:
        db.execute(update(ReplyBatchItem).where(ReplyBatchItem.status == "processing")
                   .values(lease_until=datetime.now(UTC) - timedelta(seconds=1)))
    assert lab.run()
    assert not lab.run()
    assert lab.sends == [(provider, ADDRESS)] and lab.calls == ["extract", "reply"]
    assert sum(row["status"] == "submitted" for row in lab.status(preview)["conversations"]) == 1
    assert not any(row["status"] == "eligible" for row in lab.preview("send")["conversations"])


@pytest.mark.parametrize("interruption", ["manual", "cancel", "emergency"])
def test_in_flight_reply_can_be_fenced_before_sending(lab, interruption):
    with lab.sessions.begin() as db:
        conversation, _ = lab.create(db, phone=TARGET)
    lab.activate("meta")
    batch = lab.approve(lab.preview("send"))
    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(10)

    lab.before_reply = pause
    with ThreadPoolExecutor() as pool:
        work = pool.submit(lab.run)
        try:
            assert entered.wait(10)
            if interruption == "manual":
                with lab.sessions() as db:
                    send_text(db, lab.whatsapp, lab.meta, user_id=lab.owner, conversation_id=conversation,
                              key=uuid4(), content="Réponse manuelle")
            elif interruption == "cancel":
                assert lab.client.post(f"{URL}/{batch['id']}/cancel").json()["status"] == "cancelled"
            else:
                assert lab.client.post("/api/v1/account/automatic-sending/stop").status_code == 200
        finally:
            release.set()
        assert work.result(timeout=10)
    assert lab.sends == ([("meta", "Réponse manuelle")] if interruption == "manual" else [])
    assert lab.status(batch)["conversations"][0]["status"] == "skipped"
    assert not lab.run()


def test_budget_denial_stops_remaining_work_and_batch_is_owner_scoped(lab):
    with lab.sessions.begin() as db:
        for _ in range(3):
            lab.create(db, greeting=True)
    preview = lab.preview()
    lab.current_owner = lab.other
    assert lab.client.get(f"{URL}/{preview['id']}").status_code == 404
    assert lab.client.post(f"{URL}/{preview['id']}/cancel").status_code == 404
    lab.current_owner = lab.owner
    lab.approve(preview)
    assert lab.run() and lab.calls == ["extract", "reply"]
    with lab.sessions.begin() as db:
        booked = db.scalar(select(func.sum(AIAttempt.booked)))
        db.add(AIAccountPolicy(owner_id=lab.owner, daily_limit=booked, monthly_limit=booked,
                               changed_at=datetime.now(UTC) - timedelta(minutes=2)))
    assert lab.run() and not lab.run()
    assert lab.status(preview)["status"] == "blocked"
    assert lab.calls == ["extract", "reply"] and not lab.sends
    with lab.sessions() as db:
        assert db.scalar(select(func.count()).where(AIAttempt.outcome == "budget_blocked")) == 1


def test_cancel_skips_queued_items_without_model_calls(lab):
    with lab.sessions.begin() as db:
        for _ in range(3):
            lab.create(db, greeting=True)
    batch = lab.approve(lab.preview())
    result = lab.client.post(f"{URL}/{batch['id']}/cancel").json()
    assert result["status"] == "cancelled"
    assert all(row["status"] == "skipped" for row in result["conversations"])
    assert lab.approve(batch)["status"] == "cancelled"
    assert not lab.run() and not lab.calls


def test_critical_storage_pauses_new_batch_work_without_losing_approval(lab):
    with lab.sessions.begin() as db:
        lab.create(db, greeting=True)
    preview = lab.preview()
    with (
        patch("app.reply_suggestions.batch_router.storage_is_critical", return_value=True),
        patch("app.reply_suggestions.batch_worker.storage_is_critical", return_value=True),
    ):
        assert lab.client.post(f"{URL}/preview", json={"mode": "draft"}).status_code == 503
        response = lab.client.post(f"{URL}/{preview['id']}/approve", json={"mode": "draft", "authorized": True})
        assert response.status_code == 503
        assert lab.status(preview)["status"] == "preview"
    lab.approve(preview)
    with patch("app.reply_suggestions.batch_worker.storage_is_critical", return_value=True):
        assert not lab.run()
        assert lab.status(preview)["conversations"][0]["status"] == "queued"
        assert not lab.calls

    assert lab.run()
    assert lab.status(preview)["conversations"][0]["status"] == "prepared"
    assert not lab.sends


def test_dispatch_guard_rechecks_after_manual_reply(lab):
    with lab.sessions.begin() as db:
        conversation, _ = lab.create(db, phone=TARGET)
    lab.activate("meta")
    batch = lab.approve(lab.preview("send"))
    normal = batch_worker.send_prepared

    def interleave(*args, **kwargs):
        with lab.sessions() as db:
            send_text(db, lab.whatsapp, lab.meta, user_id=lab.owner, conversation_id=conversation,
                      key=uuid4(), content="Réponse manuelle")
        return normal(*args, **kwargs)

    with patch.object(batch_worker, "send_prepared", side_effect=interleave):
        assert lab.run()
    assert lab.sends == [("meta", "Réponse manuelle")]
    assert lab.status(batch)["conversations"][0]["reason"] in ("outdated", "delivery_blocked")


def test_gowa_target_discovery_and_activation_are_owner_scoped(lab):
    path = "/api/v1/account/automatic-sending"
    available = lab.client.get(f"{path}/targets").json()
    assert available["meta_phone_number"] == "12025550102"
    assert available["gowa"] == [
        {"id": str(lab.gowa_id), "label": "12025550101", "phone_number": "12025550101"}
    ]
    lab.activate("gowa")
    assert lab.client.get(f"{path}/targets").json()["active_account_id"] == str(lab.gowa_id)
    lab.current_owner = lab.other
    other_targets = lab.client.get(f"{path}/targets").json()
    assert other_targets["meta_phone_number"] is None
    assert other_targets["gowa"] == []
    assert lab.client.patch(f"{path}?account_id={lab.gowa_id}", json={"enabled": True}).status_code == 409


@pytest.fixture
def production_lab(lab, monkeypatch):
    now = datetime.now(UTC)
    with lab.sessions.begin() as db:
        db.get(User, lab.owner).auto_prepare_replies = True
        db.add(AIAccountPolicy(
            owner_id=lab.owner, daily_limit=10**10, monthly_limit=10**11, changed_at=now,
        ))
        db.get(AIPrice, 1).model = "deepseek-flash"
        sessions = {}
        for name, owner, fresh in (
            ("owner", lab.owner, True), ("stale", lab.owner, False), ("other", lab.other, True),
        ):
            token = sessions[name] = generate_session_token()
            db.add(UserSession(
                user_id=owner, token_hash=hash_session_token(token), last_activity_at=now,
                expires_at=now + timedelta(hours=1),
                mfa_verified_at=now if fresh else now - timedelta(hours=1),
            ))
    config = GoWASettings(
        _env_file=None, base_url="https://gowa.example.test",
        enabled=True, outbound_enabled=True, automatic_enabled=True,
        devices={"lab": {"api_key": "a" * 32, "webhook_secret": "b" * 32, "production_auto_send": True,
                         "production_send_api_key": PRODUCTION_KEY}},
    )
    monkeypatch.delitem(app.dependency_overrides, get_current_user)
    origin = "http://testserver"
    monkeypatch.setitem(
        app.dependency_overrides, get_auth_settings,
        lambda: AuthSettings(_env_file=None, csrf_trusted_origins=[origin], recent_mfa_seconds=600),
    )
    ai = DeepSeekSettings(_env_file=None, enabled=True, api_key="test-only", model="deepseek-flash")
    lab.extractor.model = ai.model
    with (
        patch("app.reply_suggestions.router._production_gowa_settings", return_value=config),
        patch("app.reply_suggestions.router.provider_settings", return_value=ai),
        patch("app.reply_suggestions.production.DeepSeekSettings", return_value=ai),
        patch("app.whatsapp.automatic_target.GoWASettings", return_value=config),
        patch("app.conversations.service.GoWASettings", return_value=config),
        patch("app.reply_suggestions.router.GoWAClient", side_effect=lambda *args, **kwargs:
              GoWAClient(*args, **kwargs, transport=httpx.MockTransport(lab.dispatch))),
    ):
        lab.production_headers = {
            name: {"Origin": origin, "Cookie": f"bi3li_session={token}"}
            for name, token in sessions.items()
        }
        yield lab


def test_production_authorization_requires_owner_mfa_confirmation_and_budgets(production_lab):
    lab = production_lab
    url = f"{PRODUCTION}/{lab.gowa_id}"
    authorize = {"enabled": True, "confirm": True}
    headers = lab.production_headers
    assert lab.client.get(PRODUCTION, headers=headers["other"]).json()["accounts"] == []
    assert lab.client.patch(url, json=authorize, headers=headers["other"]).status_code == 404
    assert lab.client.patch(url, json=authorize, headers=headers["stale"]).status_code == 403
    assert lab.client.patch(url, json={"enabled": True}, headers=headers["owner"]).status_code == 400
    with lab.sessions.begin() as db:
        db.get(AIAccountPolicy, lab.owner).monthly_limit = None
    assert lab.client.patch(url, json=authorize, headers=headers["owner"]).status_code == 409
    with lab.sessions.begin() as db:
        db.get(AIAccountPolicy, lab.owner).monthly_limit = 10**11
    assert lab.client.patch(url, json=authorize, headers=headers["owner"]).status_code == 204
    assert lab.client.get(PRODUCTION, headers=headers["owner"]).json()["accounts"][0]["authorized"]
    # Pausing production is always possible from the owner's signed-in session.
    assert lab.client.patch(url, json={"enabled": False}, headers=headers["stale"]).status_code == 204
    assert not lab.client.get(PRODUCTION, headers=headers["owner"]).json()["accounts"][0]["authorized"]
    assert not lab.sends


def test_production_reuses_recorded_replies_for_multiple_customers_and_fails_closed(production_lab):
    lab = production_lab
    headers = lab.production_headers["owner"]
    recipient_a, recipient_b = "12025550104", "12025550105"
    lab.production_destinations = [recipient_a, recipient_b]

    def stage(db, phone, *, age=0, alias=True, withdrawn=False, assistance=False, outbound=None):
        conversation, source = lab.create(db, provider="gowa", phone=phone, age=age, outbound=outbound)
        contact_id = db.get(Conversation, conversation).contact_id
        db.get(Message, source).whatsapp_message_id = provider_message_id(lab.gowa_id, phone, str(source))
        if alias:
            db.add(GoWAAlias(account_id=lab.gowa_id, user_id=lab.owner, contact_id=contact_id, identity=phone))
        if withdrawn:
            db.get(Contact, contact_id).auto_send_withdrawn_at = datetime.now(UTC)
        if assistance:
            db.add(ConversationAssistance(
                user_id=lab.owner, conversation_id=conversation, revision=1, opened_revision=1,
                opened_at=datetime.now(UTC),
            ))
        queries.enqueue_preparation(db, lab.owner, conversation)
        return conversation, source

    def prepare(conversation):
        with lab.sessions.begin() as db:
            db.get(ReplyPreparation, (lab.owner, conversation)).available_at = datetime.now(UTC)
        return process_next_preparation(lab.sessions, lab.extractor, lab.storage, {}, auto_transcribe=False)

    with lab.sessions.begin() as db:
        old, _ = stage(db, "12025550106", age=1)
        db.get(ReplyPreparation, (lab.owner, old)).available_at = datetime.now(UTC) + timedelta(hours=1)
    response = lab.client.patch(f"{PRODUCTION}/{lab.gowa_id}", headers=headers,
                                json={"enabled": True, "confirm": True})
    assert response.status_code == 204, response.text
    assert prepare(old)
    assert not lab.sends
    for phone in (recipient_a, recipient_b):
        with lab.sessions.begin() as db:
            conversation, _ = stage(db, phone)
        assert prepare(conversation)
        with lab.sessions.begin() as db:
            outgoing = db.scalar(select(Message).where(
                Message.conversation_id == conversation, Message.direction == "outbound",
            ))
            assert outgoing is not None and outgoing.content == ADDRESS
            outgoing.status = "delivered"
    for index, condition in enumerate((
        {"alias": False}, {"withdrawn": True}, {"assistance": True}, {"age": 24 * 60 + 1},
        {"outbound": "delivered"},
    ), start=10):
        with lab.sessions.begin() as db:
            conversation, _ = stage(db, f"120255501{index}", **condition)
        assert prepare(conversation)
    assert lab.sends == [("gowa", ADDRESS), ("gowa", ADDRESS)]
    assert not process_next_preparation(lab.sessions, lab.extractor, lab.storage, {}, auto_transcribe=False)
    with lab.sessions() as db:
        booked = db.scalars(select(AIAttempt).where(AIAttempt.owner_id == lab.owner)).all()
        assert booked and all(
            row.model == "deepseek-flash" and row.outcome == "completed"
            and row.reserved >= row.booked > 0 and row.estimated_cost == row.booked
            for row in booked
        )

    attempts = []

    def lose_response():
        attempts.append("submitted")
        raise httpx.ReadTimeout("simulated lost submission response")

    lab.before_send = lose_response
    with lab.sessions.begin() as db:
        uncertain, _ = stage(db, "12025550120")
    assert prepare(uncertain)
    assert attempts == ["submitted"]
    assert not lab.client.get(PRODUCTION, headers=headers).json()["accounts"][0]["authorized"]
    with lab.sessions.begin() as db:
        next_customer, _ = stage(db, "12025550121")
    assert prepare(next_customer)
    assert attempts == ["submitted"]
    assert lab.client.post("/api/v1/account/automatic-sending/stop", headers=headers).status_code == 200
    with lab.sessions() as db:
        assert automatic_queries.configured_gowa_activation(db, lab.owner) is None


def test_ambiguous_send_stops_batch_without_a_second_transport_attempt(lab):
    with lab.sessions.begin() as db:
        lab.create(db, phone=TARGET)
    lab.activate("meta")
    batch = lab.approve(lab.preview("send"))
    attempts = []

    def timeout():
        attempts.append("attempt")
        raise httpx.ReadTimeout("simulated ambiguous submission")

    lab.before_send = timeout
    assert lab.run()
    result = lab.status(batch)
    assert result["status"] == "blocked"
    assert result["conversations"][0]["reason"] == "uncertain"
    assert not lab.run() and attempts == ["attempt"]
    assert lab.calls == ["extract", "reply"]
    lab.activate("meta")
    next_preview = lab.preview("send")
    assert next_preview["conversations"][0]["reason"] == "unresolved_send"
    assert not lab.run() and attempts == ["attempt"]


def test_burst_prepares_one_reply_for_multiple_live_messages(lab):
    with lab.sessions.begin() as db:
        conversation, latest = lab.create(db)
        source = db.get(Message, latest)
        db.add(Message(
            user_id=lab.owner, conversation_id=conversation, direction="inbound", message_type="text",
            content=CAPTURE[0]["message"]["text"], status="received",
            message_timestamp=source.message_timestamp - timedelta(seconds=1),
            created_at=source.created_at - timedelta(seconds=1),
        ))
    batch = lab.approve(lab.preview())
    assert lab.run() and not lab.run()
    assert lab.calls == ["extract", "extract", "reply"]
    assert lab.status(batch)["conversations"][0]["status"] == "prepared"
    assert not lab.sends


@pytest.mark.parametrize(("mode", "interruption"), [
    ("draft", "cancel"), ("send", "cancel"), ("send", "emergency"), ("draft", "emergency"),
])
def test_stop_between_worker_check_and_ai_reservation(lab, mode, interruption):
    with lab.sessions.begin() as db:
        lab.create(db, phone=TARGET)
    if mode == "send":
        lab.activate("meta")
    batch = lab.approve(lab.preview(mode))
    complete = lab.extractor.complete_json

    def stop_before_reserving(*args, **kwargs):
        lab.stop(batch, interruption)
        return complete(*args, **kwargs)

    with patch.object(lab.extractor, "complete_json", side_effect=stop_before_reserving):
        assert lab.run()
    assert not lab.calls and not lab.sends and not lab.run()
    assert lab.status(batch)["status"] == "cancelled"
    with lab.sessions() as db:
        assert db.scalar(select(func.count()).select_from(AIAttempt)) == 0


@pytest.fixture
def slow_clock(lab, monkeypatch):
    # Keep the whole scenario inside a known budget day regardless of the wall clock.
    now = (datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)

    def current(_db=None):
        return now

    def advance(delta):
        nonlocal now
        now += delta

    class SimulatedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    for module in (ai_service, batch_queries, batch_service, batch_worker):
        monkeypatch.setattr(module, "database_time", current)
    for module in (automatic_queries, conversation_service):
        monkeypatch.setattr(module, "datetime", SimulatedDateTime)
    lab.now = current
    return advance


def test_slow_batch_keeps_processing_past_five_minutes(lab, slow_clock):
    with lab.sessions.begin() as db:
        for _ in range(6):
            lab.create(db, greeting=True)
    started = lab.now()
    batch = lab.approve(lab.preview())
    lab.before_completion = lambda: slow_clock(timedelta(seconds=40))
    for _ in range(4):
        assert lab.run()
    assert lab.now() - started == timedelta(minutes=5, seconds=20)
    assert sum(row["status"] == "queued" for row in lab.status(batch)["conversations"]) == 2
    assert lab.run() and lab.run() and not lab.run()
    result = lab.status(batch)
    assert result["status"] == "completed"
    assert all(row["status"] == "prepared" for row in result["conversations"])
    assert lab.calls == ["extract", "reply"] * 6 and not lab.sends


@pytest.mark.parametrize(("restriction", "reason"), [
    ("none", None),
    ("new_message", "changed"),
    ("policy", "ai_unavailable"),
    ("budget", "ai_unavailable"),
    ("window", "window_closed"),
    ("approval_expiry", "ai_unavailable"),
])
def test_delayed_batch_still_enforces_release_safeguards(lab, slow_clock, restriction, reason):
    with lab.sessions.begin() as db:
        conversation, _ = lab.create(db, phone=TARGET, age=1436 if restriction == "window" else 15)
    lab.activate("meta")
    batch = lab.approve(lab.preview("send"))
    slow_clock(timedelta(minutes=61 if restriction == "approval_expiry" else 6))
    with lab.sessions.begin() as db:
        if restriction == "new_message":
            db.get(Conversation, conversation).read_version += 1
        elif restriction == "policy":
            # Same visible "on" state after pause/re-enable, but a different policy epoch.
            db.get(AIPolicy, 1).changed_at = lab.now()
        elif restriction == "budget":
            db.get(AIPolicy, 1).daily_limit = 0
    assert lab.run() and not lab.run()
    item = lab.status(batch)["conversations"][0]
    assert item["reason"] == reason
    if restriction == "none":
        assert item["status"] == "submitted"
        assert lab.calls == ["extract", "reply"] and lab.sends == [("meta", ADDRESS)]
        return
    assert not lab.calls and not lab.sends
    if restriction == "budget":
        with lab.sessions() as db:
            assert db.scalar(select(AIAttempt.outcome)) == "budget_blocked"
