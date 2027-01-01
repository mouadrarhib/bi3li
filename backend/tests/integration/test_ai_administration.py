from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.ai_admin.models import AIAccountPolicy, AIAttempt, AIPolicy, AIPrice
from app.ai_admin.report import snapshot
from app.ai_admin.service import (
    AI_UNAVAILABLE,
    Accounting,
    AIBlocked,
    Rates,
    Usage,
    ai_scope,
    background_ai,
)
from app.auth.dependencies import get_auth_settings
from app.auth.models import User, UserSession
from app.auth.security import generate_session_token, hash_password, hash_session_token
from app.contacts.models import Contact
from app.conversations.models import Conversation
from app.conversations.models import Message as InboxMessage
from app.conversations.router import get_send_settings
from app.core.config import AuthSettings, DeepSeekSettings, WhatsAppSettings
from app.customer_intelligence.provider import (
    AIUnavailable,
    DeepSeekExtractor,
    TransientExtractionError,
)
from app.customer_intelligence.router import get_deepseek
from app.customer_intelligence.schemas import Message
from app.db.session import get_db, get_session_factory
from app.main import app
from app.operations.config import GIB
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.models import WhatsAppAccount
from evaluation.transport import EvaluationTransport
from tests.integration.conftest import isolated_postgres
from tests.integration.customer_intelligence.conftest import inbox_factory

ORIGIN = "http://testserver"
ADMIN = "/api/v1/administration/ai"
MODEL = "budget-test-model"
RATES = Rates(6, 300, 1200)


@pytest.fixture(scope="module")
def ai_sessions():
    with isolated_postgres() as (engine, _):
        yield sessionmaker(bind=engine)


@pytest.fixture
def ledger(ai_sessions):
    with ai_sessions.begin() as db:
        db.execute(delete(AIAttempt))
        db.execute(delete(AIAccountPolicy))
        db.execute(delete(AIPrice))
        gate = db.get(AIPolicy, 1)
        gate.enabled = False
        gate.daily_limit = gate.monthly_limit = None
        gate.changed_at = datetime(2026, 1, 1, tzinfo=UTC)
        db.add(AIPrice(model=MODEL, cached_input=6, uncached_input=300, output=1200))
    return ai_sessions


def user_account(sessions, *, admin=False, recent=True, owner_id=None):
    token = generate_session_token()
    now = datetime.now(UTC)
    with sessions.begin() as db:
        user = db.get(User, owner_id) if owner_id else User(
            email=f"{uuid4().hex}@example.test", full_name="Fixture", hashed_password="!",
        )
        user.is_admin = admin
        db.add(user)
        db.flush()
        db.add(UserSession(
            user_id=user.id, token_hash=hash_session_token(token), expires_at=now + timedelta(hours=2),
            mfa_verified_at=now if recent else now - timedelta(hours=1),
        ))
        return user.id, token


def configure(sessions, daily, monthly):
    with sessions.begin() as db:
        gate = db.get(AIPolicy, 1)
        gate.enabled = True
        gate.daily_limit = daily
        gate.monthly_limit = monthly


@pytest.mark.parametrize(("available", "state"), [(9 * GIB, "warning"), (GIB // 2, "critical")])
def test_app_starts_and_keeps_login_and_inbox_open_at_low_space(ledger, monkeypatch, available, state):
    owner_id, token = user_account(ledger, admin=True)
    password = "Synthetic-local-password!"
    with ledger.begin() as db:
        user = db.get(User, owner_id)
        user.hashed_password = hash_password(password)
        user.email = email = f"{owner_id}@example.com"

    for key, value in (
        ("DEEPSEEK_ENABLED", "false"), ("GOWA_ENABLED", "false"),
        ("META_WABA_ID", "disabled"), ("ASR_AUTO_TRANSCRIBE", "true"),
    ):
        monkeypatch.setenv(key, value)

    def database():
        with ledger() as db:
            yield db

    asr = MagicMock()
    asr.__enter__.return_value.status = 200
    isolated_url = ledger.kw["bind"].url
    with (
        patch.dict(app.dependency_overrides, {
            get_db: database,
            get_auth_settings: lambda: AuthSettings(_env_file=None, csrf_trusted_origins=[ORIGIN]),
        }),
        patch("app.commercial.worker.get_session_factory", return_value=ledger),
        patch("app.transcription.notifications.DatabaseSettings",
              return_value=SimpleNamespace(url=isolated_url.set(host=isolated_url.query["host"]))),
        patch("app.notifications.push_service.get_vapid", return_value=None),
        patch("app.operations.storage.disk_usage", return_value=SimpleNamespace(total=117 * GIB, free=available)),
        patch("app.operations.service.urlopen", return_value=asr),
        patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("Unexpected network")),
        TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client,
    ):
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/health/db").status_code == 200
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200
        assert login.json()["status"] == "mfa_setup_required"
        client.cookies.set("bi3li_session", token)
        assert client.get("/api/v1/conversations").status_code == 200
        assert client.get("/api/v1/ai/availability").json() == {"available": False}
        result = client.get("/api/v1/operations")
        assert result.status_code == 200
        checks = {row["name"]: row["state"] for row in result.json()["checks"]}
        assert checks["Media filesystem"] == state
        assert checks["ASR"] == "ok"


def test_concurrent_daily_and_monthly_enforcement_with_account_override(ledger):
    a, _ = user_account(ledger)
    b, _ = user_account(ledger)
    cost = RATES.ceiling(200, 20)
    configure(ledger, 3 * cost, 2 * cost)
    with ledger.begin() as db:
        db.add(AIAccountPolicy(owner_id=a, paused=False, daily_limit=cost, monthly_limit=cost))

    def reserve(owner):
        with ai_scope(owner, "reply"):
            try:
                return owner, Accounting(ledger).reserve(MODEL, 200, 20)
            except AIBlocked:
                return owner, None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, [a] * 4 + [b] * 4))
    accepted = [result for result in results if result[1] is not None]
    assert [owner for owner, _ in accepted].count(a) <= 1
    assert len(accepted) == 2
    with ledger() as db:
        attempts = list(db.scalars(select(AIAttempt)))
        assert len(attempts) == 8
        assert sum(attempt.booked for attempt in attempts) == 2 * cost
        assert sum(attempt.outcome == "budget_blocked" for attempt in attempts) == 6


def test_unknown_usage_restart_and_month_rollover_keep_original_charge(ledger):
    owner, _ = user_account(ledger)
    cost = RATES.ceiling(100, 20)
    configure(ledger, cost, cost)
    before = datetime(2026, 6, 30, 23, 59, tzinfo=UTC)
    after = before + timedelta(minutes=20)
    with ai_scope(owner, "extraction"), patch("app.ai_admin.service.database_time", return_value=before):
        original = Accounting(ledger).reserve(MODEL, 100, 20)
        with pytest.raises(AIBlocked):
            Accounting(ledger).reserve(MODEL, 100, 20)
    with patch("app.ai_admin.report.database_time", return_value=after), ledger() as db:
        report = snapshot(db, None)
        assert report.outcomes["interrupted"] == 1
        assert report.total.incomplete_cost == 1 and report.total.planned_or_booked == cost
        assert report.monthly_budget.remaining == cost
    with patch("app.ai_admin.service.database_time", return_value=after):
        with background_ai(before), ai_scope(owner, "extraction"), pytest.raises(AIBlocked):
            Accounting(ledger).reserve(MODEL, 100, 20)
        with ai_scope(owner, "extraction"):
            retry = Accounting(ledger).reserve(MODEL, 100, 20)
    Accounting(ledger).settle(retry, outcome="completed", usage=Usage(10, 5), status=200, elapsed_ms=23)
    with ledger() as db:
        assert db.get(AIAttempt, original.id).booked == cost
        assert db.get(AIAttempt, retry.id).booked == 9000
        assert db.scalar(select(AIAttempt).where(AIAttempt.outcome == "stale_background"))


def test_transport_retries_booked_separately_and_unknown_usage_is_retained(ledger):
    owner, _ = user_account(ledger)
    configure(ledger, 1_000_000_000, 1_000_000_000)
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 9, "prompt_cache_hit_tokens": 20,
                      "prompt_cache_miss_tokens": 20},
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as client, ai_scope(owner, "reply"):
        provider = DeepSeekExtractor(client, model=MODEL, accounting=Accounting(ledger))
        with pytest.raises(TransientExtractionError):
            provider.complete_json("private prompt", {}, max_tokens=512)
        assert provider.complete_json("private prompt", {}, max_tokens=512).raw_json == "{}"
        with ledger.begin() as db:
            db.add(AIAccountPolicy(owner_id=owner, paused=True))
        with pytest.raises(AIUnavailable):
            provider.complete_json("private prompt", {}, max_tokens=512)
    assert len(calls) == 2
    with ledger() as db:
        failed, success, denied = list(db.scalars(select(AIAttempt).order_by(AIAttempt.started_at)))
        assert failed.outcome == "http_error" and failed.booked == failed.reserved > 0
        assert failed.estimated_cost is None and failed.prompt_tokens is None
        assert success.outcome == "completed" and success.booked == 16_920
        assert success.price_id == failed.price_id and success.latency_ms >= 0
        assert denied.outcome == "paused" and denied.reserved == denied.booked == 0


def test_platform_admin_permissions_and_private_manual_fallback(ledger):
    box = inbox_factory(ledger)()
    salesperson, seller_token = user_account(ledger, owner_id=box.user_id)
    mid = box.stage(Message(
        source_message_id="synthetic", source_part="text", speaker="customer", revision=1,
        text="Bonjour, est-ce disponible ?",
    ))
    _, admin_token = user_account(ledger, admin=True)
    _, stale_token = user_account(ledger, admin=True, recent=False)
    key = uuid4().hex
    settings = DeepSeekSettings(_env_file=None, enabled=True, model=MODEL, api_key=key)
    send_settings = WhatsAppSettings(
        _env_file=None, outbound_enabled=True, waba_id="123", phone_number_id="456",
        api_version="v99.0", display_number="12025550101", authorized_recipient="12025550100",
        access_token=uuid4().hex, app_secret=uuid4().hex, verify_token=uuid4().hex,
    )
    with ledger.begin() as db:
        conversation = db.get(Conversation, box.conversation_id)
        db.get(Contact, conversation.contact_id).whatsapp_id = send_settings.authorized_recipient
        account = db.get(WhatsAppAccount, conversation.whatsapp_account_id)
        account.waba_id, account.phone_number_id = send_settings.waba_id, send_settings.phone_number_id
    sent = []

    def simulate(request):
        sent.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.synthetic.manual"}]})

    def database():
        with ledger() as db:
            yield db

    def client(token=None, *, origin=True):
        return TestClient(app, base_url=ORIGIN, cookies={"bi3li_session": token} if token else None,
                          headers={"Origin": ORIGIN} if origin else {})

    with (
        patch.dict(app.dependency_overrides, {
            get_db: database, get_session_factory: lambda: ledger,
            get_auth_settings: lambda: AuthSettings(_env_file=None, csrf_trusted_origins=[ORIGIN]),
            get_send_settings: lambda: send_settings,
        }),
        patch("app.ai_admin.router.provider_settings", return_value=settings),
        patch("app.customer_intelligence.router.DeepSeekSettings", return_value=settings),
        patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("Unexpected network")) as provider,
        patch("app.conversations.router.WhatsAppCloudClient",
              side_effect=lambda settings: WhatsAppCloudClient(settings, transport=httpx.MockTransport(simulate))),
    ):
        seller, admin, stale = client(seller_token), client(admin_token), client(stale_token)
        payload = {"enabled": True, "daily_limit": 300_000_000, "monthly_limit": 300_000_000}
        assert client().get(ADMIN).status_code == 401
        assert seller.get(ADMIN).status_code == seller.get("/api/v1/operations").status_code == 403
        assert seller.put(f"{ADMIN}/policy", json=payload).status_code == 403
        assert seller.put(f"{ADMIN}/accounts/{salesperson}", json={
            "paused": False, "daily_limit": 10, "monthly_limit": 10,
        }).status_code == 403
        price = {"model": MODEL, "cached_input": 4, "uncached_input": 200, "output": 1000}
        assert seller.post(f"{ADMIN}/prices", json=price).status_code == 403
        assert stale.put(f"{ADMIN}/policy", json=payload).status_code == 403
        assert client(admin_token, origin=False).put(f"{ADMIN}/policy", json=payload).status_code == 403
        assert admin.put(f"{ADMIN}/policy", json=payload).status_code == 204
        original_price = admin.get(ADMIN).json()["price"]["id"]
        assert admin.post(f"{ADMIN}/prices", json=price).json()["id"] != original_price
        assert admin.put(f"{ADMIN}/accounts/{salesperson}", json={
            "paused": True, "daily_limit": 10, "monthly_limit": 10,
        }).status_code == 204
        report = admin.get(ADMIN)
        assert report.status_code == 200 and key not in report.text and report.headers["cache-control"] == "no-store"
        assert seller.get("/api/v1/ai/availability").json() == {"available": False}
        with ledger() as db:
            assert db.get(Conversation, box.conversation_id).user_id == salesperson
        thread = f"/api/v1/conversations/{box.conversation_id}"
        assert admin.get(thread).status_code == 404
        assert seller.get(thread).status_code == seller.get(f"{thread}/messages").status_code == 200
        assert seller.get(f"{thread}/fiche").status_code == 200
        for path in ("resources", "labels", "commercial/summary", "notifications"):
            assert seller.get(f"/api/v1/{path}").status_code == 200
        assert seller.post(f"{thread}/messages/{mid}/analyze", params={"evaluate": True}).status_code == 403
        paused = seller.post(f"{thread}/messages/{mid}/analyze")
        assert paused.status_code == 503 and paused.json() == {"detail": AI_UNAVAILABLE}
        assert seller.post(f"{thread}/messages", headers={"Idempotency-Key": str(uuid4())},
                           json={"content": "Bonjour, je vérifie."}).status_code == 201
        assert len(sent) == 1 and sent[0].url.path.endswith("/456/messages")
    provider.assert_not_called()


def test_authorized_history_rejection_is_private_and_charged_once(ledger):
    box = inbox_factory(ledger)()
    _, admin = user_account(ledger, owner_id=box.user_id, admin=True)
    _, stale = user_account(ledger, owner_id=box.user_id, admin=True, recent=False)
    _, seller = user_account(ledger)
    message_id = box.stage(Message(
        source_message_id="history", source_part="text", revision=1, speaker="customer",
        text="Private synthetic conversation",
    ))
    with ledger.begin() as db:
        db.get(InboxMessage, message_id).provider_metadata = {"history_recovered": True}
    configure(ledger, 1_000_000_000, 1_000_000_000)

    def respond(_request):
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "{"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 2,
                      "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 90},
        })

    def database():
        with ledger() as db:
            yield db

    path = f"/api/v1/conversations/{box.conversation_id}/messages/{message_id}/analyze"

    def client(token):
        return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN},
                          cookies={"bi3li_session": token})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        provider = DeepSeekExtractor(http, model=MODEL, accounting=Accounting(ledger))
        with patch.dict(app.dependency_overrides, {
            get_db: database, get_session_factory: lambda: ledger, get_deepseek: lambda: provider,
            get_auth_settings: lambda: AuthSettings(_env_file=None, csrf_trusted_origins=[ORIGIN]),
        }), client(admin) as authorized, client(stale) as expired, client(seller) as salesperson:
            assert expired.post(path, params={"historical": True}).status_code == 403
            assert salesperson.post(path, params={"historical": True}).status_code == 403
            assert authorized.post(path).status_code == 404
            for reused in (False, True):
                result = authorized.post(path, params={"historical": True}).raise_for_status().json()
                assert result["reused_receipt"] is reused and result["processing_outcome"] == "failed"
            report = authorized.get(ADMIN).raise_for_status().json()
            incident = next(row for row in report["extraction_incidents"] if row["message_id"] == str(message_id))
            assert incident["issue_codes"] == ["invalid_json"] and incident["outcome"] == "failed"
            assert "Private synthetic conversation" not in str(report)
            assert salesperson.get(ADMIN).status_code == 403
        with ledger() as db:
            attempt = db.scalars(select(AIAttempt)).one()
            assert attempt.outcome == "completed"
            assert attempt.estimated_cost == attempt.booked == RATES.estimate(Usage(100, 2, 10))


def test_evaluation_transport_uses_configured_admin_and_budget(ledger):
    owner, _ = user_account(ledger, admin=True)
    settings = DeepSeekSettings(_env_file=None, enabled=True, model=MODEL, api_key=uuid4().hex,
                               evaluation_owner_id=owner)
    configure(ledger, 1_000_000, 1_000_000)
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions", json={
        "model": MODEL, "max_tokens": 10, "messages": [{"content": ""}, {"content": '{"new_evidence":{}}'}],
    })
    response = httpx.Response(200, json={
        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 25, "completion_tokens": 9, "prompt_cache_hit_tokens": 10},
    })
    with (
        patch("evaluation.transport.DeepSeekSettings", return_value=settings),
        patch("evaluation.transport.get_session_factory", return_value=ledger),
        patch.object(httpx.HTTPTransport, "handle_request", return_value=response) as upstream,
        EvaluationTransport() as transport,
    ):
        transport.handle_request(request)
        configure(ledger, 0, 0)
        with pytest.raises(AIBlocked):
            transport.handle_request(request)
    upstream.assert_called_once()
    with ledger() as db:
        completed = db.scalar(select(AIAttempt).where(AIAttempt.outcome == "completed"))
        assert (completed.owner_id, completed.caller, completed.feature) == (owner, "evaluation", "extraction")
