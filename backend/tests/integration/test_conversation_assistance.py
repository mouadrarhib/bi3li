"""Synthetic assistance workflows using the authenticated API and private PostgreSQL."""

import json
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.assistance.models import AssistanceResolution, AssistanceTrigger, ConversationAssistance
from app.assistance.queries import ASSISTANCE_CHANNEL, inbox_version
from app.assistance.schemas import AssistanceReason
from app.assistance.service import record_locked
from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.conversations.queries import record_incoming_activity
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import Completion, ExtractionError
from app.customer_intelligence.router import get_deepseek
from app.customer_intelligence.schemas import Message as Source
from app.db.session import get_session_factory
from app.main import app
from app.reply_suggestions.models import AutomaticSendActivity, ReplyPreparation
from app.reply_suggestions.router import get_reply_guidance
from app.transcription.notifications import relay_assistance_notification
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage
from evaluation import workflow
from evaluation.meter import Budget, Exchange
from evaluation.reliability import specification
from evaluation.scenarios import REGRESSION
from evaluation.scorecard import grade
from tests.integration.test_customer_labels import (
    CONVERSATIONS,
    LABELS,
    ORIGIN,
    SYSTEM_ID,
    assignment,
    concurrently,
    create,
)
from tests.integration.test_customer_labels import api as label_api
from tests.unit.customer_intelligence.wire import NEW_QUOTE, PLAN, encode, event, plan

__all__ = ["label_api"]

HANDOFF = {
    "kind": "handoff",
    "language": "fr",
    "draft": None,
    "approved_text_id": None,
    "supporting_resource_ids": [],
}


def stage(api, thread, content, *, outbound=False):
    now = datetime.now(UTC)
    message_id = uuid4()
    with api.sessions.begin() as db:
        db.add(
            Message(
                id=message_id,
                user_id=api.owner.id,
                conversation_id=thread,
                message_type="text",
                content=content,
                direction="outbound" if outbound else "inbound",
                status="sent" if outbound else "received",
                message_timestamp=now,
            )
        )
        if not outbound:
            record_incoming_activity(
                db, user_id=api.owner.id, conversation_id=thread, timestamp=now
            )
    return message_id


def analyze(api, thread, message_id, content, *operations):
    source = Source(
        source_message_id=str(message_id),
        source_part="text",
        revision=1,
        text=content,
        speaker="customer",
    )
    provider = Mock()
    provider.complete.return_value = Completion({}, encode(source, *operations))
    store = PersistentConversationAnalysis(
        api.sessions, user_id=api.owner.id, conversation_id=thread
    )
    result = analyze_message(store, message_id, provider)
    assert not result.validation.issues
    return result


def detail(api, thread):
    response = api.client.get(f"{CONVERSATIONS}/{thread}", headers=api.owner.headers)
    assert response.status_code == 200
    return response.json()


def resolve(api, thread, revision, *, headers=None):
    return api.client.post(
        f"{CONVERSATIONS}/{thread}/assistance/resolve",
        json={"revision": revision},
        headers=headers if headers is not None else api.owner.headers,
    )


def account_threads(api):
    with api.sessions() as db:
        rows = db.execute(
            select(Conversation.whatsapp_account_id, Conversation.id).where(
                Conversation.user_id == api.owner.id
            )
        )
        return dict(rows.all())


def read_restarted_app():
    """Read from the production routes in a fresh Python process with no workers."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.auth.dependencies import get_auth_settings
    from app.core.config import AuthSettings
    from app.db.session import get_db

    request = json.load(sys.stdin)
    engine = create_engine(request["database"], hide_parameters=True)
    sessions = sessionmaker(bind=engine)

    def get_sql_session():
        with sessions() as db:
            yield db

    try:
        with (
            patch.dict(
                app.dependency_overrides,
                {
                    get_db: get_sql_session,
                    get_auth_settings: lambda: AuthSettings(
                        _env_file=None, csrf_trusted_origins=[ORIGIN]
                    ),
                },
            ),
            closing(TestClient(app)) as client,
        ):
            responses = [
                client.get(path, headers=request["headers"]).raise_for_status().json()
                for path in request["paths"]
            ]
        print(json.dumps(responses))
    finally:
        engine.dispose()


def test_label_and_assistance_durability_without_sending_side_effects(label_api):
    api = label_api
    owner = api.owner
    first, second = account_threads(api).values()
    inbound = stage(api, first, "Rappelez-moi.")
    analyze(api, first, inbound, "Rappelez-moi.", event("call_requested"))
    with api.sessions.begin() as db:
        user = db.get(User, owner.id)
        user.auto_prepare_replies = True
        user.auto_send_started_at = datetime.now(UTC)
        user.auto_send_recipient = "12025550100"
        db.get(Contact, owner.contact).auto_send_withdrawn_at = datetime.now(UTC)

    def sending_state():
        with api.sessions() as db:
            user = db.get(User, owner.id)
            return (
                user.auto_prepare_replies,
                user.auto_send_started_at,
                user.auto_send_recipient,
                db.get(Contact, owner.contact).auto_send_withdrawn_at,
                list(db.scalars(select(Message.id).where(Message.user_id == owner.id))),
                db.scalars(
                    select(ReplyPreparation).where(ReplyPreparation.user_id == owner.id)
                ).all(),
                db.scalars(
                    select(AutomaticSendActivity).where(AutomaticSendActivity.user_id == owner.id)
                ).all(),
            )

    before = sending_state()
    assert before[4:] == ([inbound], [], [])
    with patch("httpx.HTTPTransport.handle_request") as transport:
        keep = create(api, "À rappeler")
        remove = create(api, "À supprimer")
        optional = create(api, "Flotte")
        for label in (keep, remove, optional):
            api.client.put(
                assignment(owner.contact, label["id"]), headers=owner.headers
            ).raise_for_status()
        keep = api.client.patch(
            f"{LABELS}/{keep['id']}", headers=owner.headers, json={"color": "teal"}
        ).raise_for_status().json()
        api.client.delete(
            assignment(owner.contact, optional["id"]), headers=owner.headers
        ).raise_for_status()
        api.client.delete(f"{LABELS}/{remove['id']}", headers=owner.headers).raise_for_status()
        resolved = resolve(api, first, 1).raise_for_status().json()
        transport.assert_not_called()
    assert sending_state() == before
    assert resolved["status"] == "resolved" and resolved["revision"] == 2
    assert resolved["triggers"][0]["message_id"] == str(inbound)

    paths = [LABELS, f"{CONVERSATIONS}/{first}", f"{CONVERSATIONS}/{second}"]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from tests.integration.test_conversation_assistance import read_restarted_app; "
                "read_restarted_app()"
            ),
        ],
        input=json.dumps({
            "database": api.sessions.kw["bind"].url.render_as_string(hide_password=False),
            "headers": owner.headers,
            "paths": paths,
        }),
        text=True, capture_output=True, check=True, timeout=30,
    )
    catalog, restored_first, restored_second = json.loads(result.stdout)
    assert catalog[0]["customer_count"] == 0
    assert {label["id"]: label for label in catalog[1:]} == {
        keep["id"]: keep | {"customer_count": 1},
        optional["id"]: optional | {"customer_count": 0},
    }
    assert restored_first["labels"] == restored_second["labels"] == [keep]
    assert restored_first["assistance"] == resolved
    assert restored_second["assistance"] is None


def test_extraction_activates_multiple_reasons_with_preparation_off(label_api):
    api = label_api
    accounts = account_threads(api)
    first, second = accounts.values()
    content = "Merci de m’appeler et de me préparer un devis."
    message = stage(api, first, content)
    operations = (plan(), event("call_requested"), event("quotation_request", PLAN | NEW_QUOTE))

    with api.sessions.kw["bind"].connect() as connection:
        listener = connection.connection.driver_connection
        listener.autocommit = True
        listener.execute(f"LISTEN {ASSISTANCE_CHANNEL}")
        assert len(analyze(api, first, message, content, *operations).validation.accepted) == 3
        with closing(listener.notifies(timeout=2, stop_after=1)) as notifications:
            payload = next(notifications).payload
        with patch("app.transcription.notifications.connection_manager.publish") as publish:
            relay_assistance_notification(payload)
        owner, event_message = publish.call_args.args
        assert owner == api.owner.id
        assert event_message.type == "assistance.updated"
        assert event_message.data.conversation_id == first
        assert event_message.data.revision == 1
        listener.autocommit = False

    assistance = detail(api, first)["assistance"]
    assert assistance["status"] == "active"
    assert assistance["revision"] == 1
    assert {trigger["reason"] for trigger in assistance["triggers"]} == {
        "callback_requested",
        "quotation_requested",
    }
    assert {trigger["message_id"] for trigger in assistance["triggers"]} == {str(message)}
    assert detail(api, second)["assistance"] is None
    assert analyze(api, first, message, content, *operations).reused_receipt
    assert detail(api, first)["assistance"] == assistance

    second_message = stage(api, second, "Rappelez-moi.")
    analyze(api, second, second_message, "Rappelez-moi.", event("call_requested"))
    for account_id in (*accounts, None):
        params = {"account_id": str(account_id)} if account_id else {}
        catalog = api.client.get(LABELS, params=params, headers=api.owner.headers).json()
        assert catalog[0]["id"] == SYSTEM_ID and catalog[0]["customer_count"] == 1
        response = api.client.get(
            CONVERSATIONS, params=params | {"label_id": SYSTEM_ID}, headers=api.owner.headers
        )
        assert response.status_code == 200
        threads = {row["id"] for row in response.json()["items"]}
        expected = [accounts[account_id]] if account_id else [first, second]
        assert threads == {str(thread) for thread in expected}
        assert all(row["labels"][0]["id"] == SYSTEM_ID for row in response.json()["items"])
    assert api.client.get(LABELS, headers=api.other.headers).json()[0]["customer_count"] == 0
    assert resolve(api, first, 1, headers=api.other.headers).status_code == 404
    wrong_origin = api.owner.headers | {"Origin": "https://other.test"}
    assert resolve(api, first, 1, headers=wrong_origin).status_code == 403

    version = detail(api, first)["read_version"]
    response = api.client.post(
        f"{CONVERSATIONS}/{first}/read", json={"read_version": version}, headers=api.owner.headers
    )
    assert response.status_code == 204
    stage(api, first, "Je vérifie votre devis.", outbound=True)
    assert detail(api, first)["assistance"] == assistance


def test_revision_conflicts_idempotent_resolution_and_reactivation(label_api, tmp_path):
    api = label_api
    thread = next(iter(api.owner.threads))
    old = stage(api, thread, "Appelez-moi.")
    analyze(api, thread, old, "Appelez-moi.", event("call_requested"))
    second = stage(api, thread, "Quel prix ?")
    analyze(api, thread, second, "Quel prix ?", plan(), event("pricing_request", PLAN))
    assert resolve(api, thread, 1).status_code == 409
    resolutions = concurrently(lambda: resolve(api, thread, 2), lambda: resolve(api, thread, 2))
    assert [response.status_code for response in resolutions] == [200, 200]
    state = resolutions[0].json()
    assert state == resolutions[1].json() == detail(api, thread)["assistance"]
    assert state["revision"] == 3 and state["status"] == "resolved"
    assert state["resolved_at"] and state["resolved_by"] == str(api.owner.id)
    assert api.client.get(LABELS, headers=api.owner.headers).json()[0]["customer_count"] == 0
    assert detail(api, thread)["labels"] == []
    with api.sessions() as db:
        outbound = db.scalars(
            select(Message).where(
                Message.conversation_id == thread, Message.direction == "outbound"
            )
        ).all()
        assert outbound == []

    recommendation = {
        "intent": "human_assistance",
        "vehicle_id": None,
        "recommended_resource_ids": [],
        "human_assistance_required": True,
    }
    with mock_completion(api, tmp_path, recommendation):
        # An already resolved source does not reopen even via a different decision path.
        response = api.client.post(
            f"{CONVERSATIONS}/{thread}/messages/{second}/resource-recommendations",
            headers=api.owner.headers,
        )
        assert response.status_code == 200
    assert detail(api, thread)["assistance"] == state

    new = stage(api, thread, "Pourriez-vous me rappeler demain ?")
    with mock_completion(api, tmp_path, recommendation):
        responses = concurrently(
            lambda: api.client.post(
                f"{CONVERSATIONS}/{thread}/messages/{new}/resource-recommendations",
                headers=api.owner.headers,
            ),
            lambda: resolve(api, thread, 3),
        )
    assert responses[0].status_code == 200
    assert responses[1].status_code in {200, 409}
    active = detail(api, thread)["assistance"]
    assert active["status"] == "active" and active["revision"] == 4
    assert active["resolved_at"] is None and active["resolved_by"] is None
    assert active["triggers"][0]["message_id"] == str(new)
    assert resolve(api, thread, 3).status_code == 409
    with api.sessions() as db:
        assert db.get(ConversationAssistance, (api.owner.id, thread)).opened_revision == 4
        triggers = db.scalars(
            select(AssistanceTrigger).where(AssistanceTrigger.conversation_id == thread)
        ).all()
        assert len(triggers) == 3
        history = db.scalars(
            select(AssistanceResolution).where(AssistanceResolution.conversation_id == thread)
        ).one()
        assert history.revision == 3 and history.opened_revision == 1


def mock_completion(api, tmp_path, output, *, during=None):
    provider = Mock()

    def complete(*_args, **_kwargs):
        if during:
            during()
        if isinstance(output, Exception):
            raise output
        return Completion({}, json.dumps(output) if isinstance(output, dict) else output)

    provider.complete_json.side_effect = complete

    def guidance() -> dict[str, str]:
        return {}

    return patch.dict(
        app.dependency_overrides,
        {
            get_deepseek: lambda: provider,
            get_media_storage: lambda: MediaStorage(tmp_path),
            get_session_factory: lambda: api.sessions,
            get_reply_guidance: guidance,
        },
    )


@pytest.mark.parametrize(
    ("path", "output", "during", "status", "active"),
    [
        ("reply-suggestion", HANDOFF, False, 200, True),
        ("reply-suggestion", HANDOFF, True, 200, False),
        ("reply-suggestion", HANDOFF | {"kind": "no_reply"}, False, 200, False),
        ("reply-suggestion", "{", False, 502, False),
        ("reply-suggestion", ExtractionError("Provider unavailable"), False, 502, False),
        (
            "resource-recommendations",
            {
                "intent": "ambiguous",
                "vehicle_id": None,
                "recommended_resource_ids": [],
                "human_assistance_required": True,
            },
            False,
            200,
            False,
        ),
    ],
)
def test_on_demand_assistance_requires_an_actionable_current_decision(
    label_api, tmp_path, path, output, during, status, active
):
    api = label_api
    thread = next(iter(api.owner.threads))
    message = stage(api, thread, "Pouvez-vous faire une réservation ?")
    with mock_completion(
        api,
        tmp_path,
        output,
        during=(lambda: stage(api, thread, "Nouvelle demande.")) if during else None,
    ):
        response = api.client.post(
            f"{CONVERSATIONS}/{thread}/messages/{message}/{path}", headers=api.owner.headers
        )
    assert response.status_code == status, response.text
    assistance = detail(api, thread)["assistance"]
    assert (assistance is not None) == active


@pytest.mark.parametrize(
    ("name", "reasons"),
    [
        ("unsupported-price", ["pricing_or_negotiation"]),
        ("unapproved", ["resource_unavailable"]),
        ("withdrawal", []),
        ("malformed", []),
        ("stale", []),
        ("stop", []),
        ("partial", []),
        ("timeout", []),
        ("information", ["salesperson_review"]),
    ],
)
def test_offline_worker_assistance_does_not_change_dispatch(sessions, tmp_path, name, reasons):
    case = next(case for case in REGRESSION if case.name == name)
    report = {
        **specification(case),
        "origin": "reconstructed",
        "calls": [],
        "timings": {},
        "uploads": [],
        "dispatch": [],
    }
    exchange = Exchange(case, Budget(50_000_000), None, None, report["calls"])
    old_incoming = workflow.incoming

    def incoming(box, turn, index, enqueue):
        message_id = old_incoming(box, turn, index, enqueue)
        if name == "information" and index == 0:
            scope = {"user_id": box.user_id, "conversation_id": box.conversation_id}
            with sessions.begin() as db:
                # Start with an active review and verify the eligible automatic reply leaves it active.
                inbox_version(db, **scope, lock=True)
                record_locked(
                    db, **scope, signals={(message_id, AssistanceReason.SALESPERSON_REVIEW)}
                )
        return message_id

    with patch.object(workflow, "incoming", side_effect=incoming):
        workflow.exercise(sessions, MediaStorage(tmp_path), exchange, {}, report)
    grade(case, report)
    assert report["passed"], report["problems"]
    assert report["assistance_reasons"] == reasons
    if name == "information":
        with sessions() as db:
            state = db.scalars(
                select(ConversationAssistance).where(
                    ConversationAssistance.conversation_id == case.key("conversation")
                )
            ).one()
            assert state.resolved_at is None
