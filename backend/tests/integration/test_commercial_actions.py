"""Read the live API and resolve source records on a private PostgreSQL cluster."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import update

from app.commercial import service
from app.conversations.models import Message
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.schemas import Message as Source
from app.db.session import get_session_factory
from app.main import app
from app.resource_library.models import VehicleModel
from tests.integration.test_conversation_assistance import account_threads, resolve, stage
from tests.integration.test_customer_labels import api as label_api
from tests.integration.test_customer_labels import assignment, create
from tests.unit.customer_intelligence.wire import (
    CAR,
    NEW_QUOTE,
    PLAN,
    car,
    encode,
    event,
    fact,
    plan,
)

__all__ = ["label_api"]
PATH = "/api/v1/commercial/actions"


@pytest.fixture
def api(label_api):
    with patch.dict(app.dependency_overrides, {get_session_factory: lambda: label_api.sessions}):
        yield label_api


def queue(api, **filters):
    response = api.client.get(PATH, headers=api.owner.headers, params=filters)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def endpoint(thread):
    return f"/api/v1/conversations/{thread}/fiche"


def fiche(api, thread):
    return api.client.get(endpoint(thread), headers=api.owner.headers).raise_for_status().json()


def sales(api, thread, entry, record_id=None, *, revision=None, owner=None):
    headers = (owner or api.owner).headers
    if revision is None:
        revision = api.client.get(endpoint(thread), headers=headers).raise_for_status().json()[
            "revision"
        ]
    return api.client.post(
        f"{endpoint(thread)}/sales", headers=headers,
        json={"expected_revision": revision, "id": record_id, "entry": entry},
    ).raise_for_status().json()


def set_field(api, thread, field_id, **change):
    return api.client.patch(
        f"{endpoint(thread)}/fields/{field_id}", headers=api.owner.headers,
        json={"expected_revision": fiche(api, thread)["revision"], **change},
    ).raise_for_status().json()


def publish(api, thread, content, *operations, outbound=False):
    message_id = stage(api, thread, content, outbound=outbound)
    source = Source(
        source_message_id=str(message_id), source_part="text", revision=1, text=content,
        speaker="salesperson" if outbound else "customer",
    )
    store = PersistentConversationAnalysis(
        api.sessions, user_id=api.owner.id, conversation_id=thread,
    )
    review = store.submit(source, encode(source, *operations), message_id=message_id)
    assert not review.issues
    return message_id


def task(action, status="pending", **fields):
    return {"kind": "task", "title": action, "action": action, "status": status, **fields}


def document(status):
    return {"kind": "document", "title": "Justificatif", "status": status}


def by_record(page, record_id):
    return next(row for row in page["items"] if row["navigation"]["record_id"] == str(record_id))


def test_queue_actions_counts_and_existing_resolution_controls(api):
    first, second = account_threads(api).values()
    message_id = publish(
        api, first, "Appelez-moi et je voudrais un devis.",
        plan(), event("call_requested"), event("quotation_request", {**PLAN, **NEW_QUOTE}),
    )
    overdue = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    future = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    callback = sales(api, first, task("callback", "scheduled", due_at=overdue))
    allowed = by_record(queue(api), callback["id"])
    assert allowed["callback_permission"] == {"status": "allowed", "blocked": False, "reason": None}
    publish(api, first, "Ne m’appelez pas.", event("call_refused"))
    sales(api, first, task("follow_up", "scheduled", due_at=future))
    preparation = sales(api, first, task("quotation"))
    pending_doc = sales(api, first, document("requested"))
    received_doc = sales(api, second, document("requested"))
    sales(api, second, document("received"), received_doc["id"])
    information = sales(api, second, task("await_information"))
    finished = sales(api, second, task("follow_up"))
    sales(api, second, task("follow_up", "completed"), finished["id"])
    cancelled = sales(api, second, task("follow_up"))
    sales(api, second, task("follow_up", "cancelled"), cancelled["id"])
    sales(api, next(iter(api.other.threads)), task("follow_up"), owner=api.other)

    all_items = queue(api, period="custom", start_date="2020-01-01", end_date="2020-01-02")
    assert all_items["timezone"] == "Africa/Casablanca"
    assert all_items["counts"] == {
        "total": 8, "customers": 1, "conversations": 2, "blocked_callbacks": 1,
        "by_type": {
            "assistance": 1, "quotation_request": 1, "quotation": 1,
            "callback": 1, "follow_up": 1, "await_information": 1,
            "document_receipt": 1, "document_verification": 1,
        },
        "by_priority": {"overdue": 1, "today": 0, "undated": 6, "upcoming": 1},
    }
    blocked = by_record(all_items, callback["id"])
    assert blocked["priority"] == "overdue"
    assert blocked["callback_permission"] == {
        "status": "refused", "blocked": True, "reason": "permission_refused",
    }
    assert by_record(all_items, pending_doc["id"])["status"] == "requested"
    assert by_record(all_items, received_doc["id"])["status"] == "received"
    assert by_record(all_items, information["id"])["conversation_id"] == str(second)
    quote = next(row for row in all_items["items"] if row["action_type"] == "quotation_request")
    assert quote["navigation"]["control"] == "fiche_quotation"
    assert quote["navigation"]["message_id"] == str(message_id)
    assistance = next(row for row in all_items["items"] if row["action_type"] == "assistance")
    assert set(assistance["assistance_reasons"]) == {"callback_requested", "quotation_requested"}
    assert assistance["navigation"]["path"] == f"/conversations/{first}"

    first_page = queue(api, limit=3)
    second_page = queue(api, limit=3, cursor=first_page["next_cursor"], period="yesterday")
    third_page = queue(api, limit=3, cursor=second_page["next_cursor"])
    assert third_page["next_cursor"] is None
    pages = [first_page, second_page, third_page]
    assert [row["id"] for page in pages for row in page["items"]] == [
        row["id"] for row in all_items["items"]
    ]
    assert all(page["counts"] == all_items["counts"] for page in pages)
    only_callback = queue(api, action_type="callback", account_id=blocked["account"]["id"])
    assert only_callback["items"] == [blocked]
    assert only_callback["counts"] == {
        "total": 1, "customers": 1, "conversations": 1, "blocked_callbacks": 1,
        "by_type": {"callback": 1},
        "by_priority": {"overdue": 1, "today": 0, "undated": 0, "upcoming": 0},
    }
    only_task = queue(api, action_type="assistance")
    assert only_task["items"] == [assistance]
    assert queue(api, action_type="assistance", account_id=by_record(
        all_items, information["id"],
    )["account"]["id"])["counts"]["total"] == 0
    assert api.client.get(PATH, headers=api.owner.headers, params={
        "cursor": first_page["next_cursor"], "action_type": "callback",
    }).status_code == 422
    assert api.client.get(PATH, headers=api.other.headers, params={
        "cursor": first_page["next_cursor"],
    }).status_code == 422
    assert api.client.get(PATH, headers=api.owner.headers, params={
        "cursor": first_page["next_cursor"], "account_id": blocked["account"]["id"],
    }).status_code == 422
    assert queue(api, account_id=api.other.accounts[0])["counts"]["total"] == 0
    for invalid_period in (
        {"period": "custom", "start_date": "2026-04-01"},
        {"period": "custom", "start_date": "2026-04-02", "end_date": "2026-04-01"},
        {"period": "today", "start_date": "2026-04-01", "end_date": "2026-04-01"},
        {"period": "custom", "start_date": "20260401", "end_date": "2026-04-01"},
    ):
        assert api.client.get(PATH, headers=api.owner.headers, params=invalid_period).status_code == 422
    assert api.client.get(PATH).status_code == 401

    assert resolve(api, first, assistance["navigation"]["revision"]).status_code == 200
    sales(api, first, task("callback", "cancelled", due_at=overdue), callback["id"])
    sales(api, first, task("quotation", "completed"), preparation["id"])
    sales(api, second, document("verified"), received_doc["id"])
    after = queue(api)
    assert after["counts"]["total"] == 4
    assert after["counts"]["blocked_callbacks"] == 0
    assert quote["id"] in {row["id"] for row in after["items"]}
    assert blocked["id"] not in {row["id"] for row in after["items"]}

    # Use the ordinary ledger outcome; a preparation task alone does not fulfill a quote.
    publish(api, first, "Voici votre devis.", event(
        "quotation_delivered", {
            "opportunity_id": quote["project"]["id"],
            "quotation_id": quote["navigation"]["record_id"],
        },
    ), outbound=True)
    assert queue(api)["counts"]["total"] == 3


def test_filters_bind_model_and_stage_to_one_project_and_one_account(api):
    threads = account_threads(api)
    first_account, second_account = threads
    first, second = threads.values()
    with api.sessions.begin() as db:
        clio = VehicleModel(user_id=api.owner.id, make="Renault", model="Clio")
        sandero = VehicleModel(user_id=api.owner.id, make="Dacia", model="Sandero")
        foreign_model = VehicleModel(user_id=api.other.id, make="Renault", model="Clio")
        db.add_all([clio, sandero, foreign_model])
        db.flush()
        clio_id, sandero_id, foreign_id = clio.id, sandero.id, foreign_model.id
    publish(
        api, first, "Une Clio ou une Sandero.", plan(), car(), fact("model", "Clio", CAR),
        car(operation_id="alternative", evidence="Sandero", evidence_start=16),
        fact("model", "Sandero", {**PLAN, "vehicle_id": {"local": "alternative"}}),
        fact("sales_stage", "won", PLAN),
    )
    publish(api, first, "Une Sandero aussi.", plan(), car(), fact("model", "Sandero", CAR))
    projects = fiche(api, first)["opportunities"]
    clio_project, sandero_project = (project["id"] for project in projects)
    clio_stage = f"opportunity:{clio_project}:sales_stage"
    sandero_stage = f"opportunity:{sandero_project}:sales_stage"
    set_field(api, first, clio_stage, action="set", value="qualified")
    set_field(api, first, sandero_stage, action="set", value="proposal")
    clio_vehicle = next(
        vehicle["id"] for vehicle in projects[0]["vehicles"]
        if any(field["field"] == "model" and field["value"] == "Clio" for field in vehicle["fields"])
    )
    quoted = {
        "opportunity_id": clio_project, "vehicle_id": clio_vehicle, **NEW_QUOTE,
    }
    publish(api, first, "Un devis pour la Clio.", event("quotation_request", quoted))
    clio_task = sales(api, first, task("follow_up", opportunity_id=clio_project))
    sales(api, first, task("quotation", opportunity_id=sandero_project))
    sales(api, second, task("await_information"))
    own_label = create(api, "Prospect")
    foreign_label = create(api, "Prospect", principal=api.other)
    assert api.client.put(
        assignment(api.owner.contact, own_label["id"]), headers=api.owner.headers,
    ).status_code == 204

    scoped = queue(api, account_id=first_account, label_id=own_label["id"], model_id=clio_id,
                   sales_stage="qualified")
    assert scoped["counts"]["total"] == 3
    assert by_record(scoped, clio_task["id"])["project"]["sales_stage"] == "qualified"
    assert {row["action_type"] for row in scoped["items"]} == {
        "assistance", "quotation_request", "follow_up",
    }
    same_project_other_vehicle = queue(api, model_id=sandero_id, sales_stage="qualified")
    assert {row["action_type"] for row in same_project_other_vehicle["items"]} == {
        "assistance", "follow_up",
    }
    assert queue(api, label_id=own_label["id"], account_id=second_account)["counts"]["total"] == 1
    for mismatched in (
        {"model_id": clio_id, "sales_stage": "proposal"}, {"model_id": foreign_id},
        {"label_id": foreign_label["id"]}, {"model_id": clio_id, "account_id": second_account},
        {"sales_stage": "won"},
    ):
        assert queue(api, **mismatched)["counts"]["total"] == 0

    set_field(api, first, clio_stage, action="clear")
    assert queue(api, model_id=clio_id, sales_stage="qualified")["counts"]["total"] == 0
    assert queue(api, model_id=clio_id, sales_stage="unassigned")["counts"]["total"] == 3
    model_field = f"vehicle:{quoted['vehicle_id']}:model"
    set_field(api, first, model_field, action="set", value="Dacia Sandero")
    assert queue(api, model_id=clio_id)["counts"]["total"] == 0
    assert queue(api, model_id=sandero_id)["counts"]["total"] == 4
    set_field(api, first, clio_stage, action="set", value="won")
    assert {row["action_type"] for row in queue(api, sales_stage="won")["items"]} == {
        "assistance", "follow_up",
    }


def test_fulfillment_removed_on_failed_send_and_withdrawal_closes_quote(api):
    thread = next(iter(api.owner.threads))
    publish(api, thread, "Un devis, s'il vous plaît.", plan(),
            event("quotation_request", {**PLAN, **NEW_QUOTE}))
    request = next(row for row in queue(api)["items"] if row["action_type"] == "quotation_request")
    scope = {
        "opportunity_id": request["project"]["id"],
        "quotation_id": request["navigation"]["record_id"],
    }
    delivered = publish(api, thread, "Voici votre devis.", event("quotation_delivered", scope),
                        outbound=True)
    assert queue(api)["counts"]["by_type"].get("quotation_request", 0) == 0
    with api.sessions.begin() as db:
        db.execute(update(Message).where(Message.id == delivered).values(status="failed"))
    assert by_record(queue(api), request["navigation"]["record_id"])["id"] == request["id"]
    publish(api, thread, "Je retire ma demande de devis.", event("quotation_withdrawn", scope))
    assert queue(api)["counts"]["by_type"].get("quotation_request", 0) == 0


def test_callback_stays_open_but_blocked_after_consent_evidence_is_retracted(api):
    thread = next(iter(api.owner.threads))
    publish(api, thread, "Appelez-moi.", event("call_requested"))
    consent = next(
        event for event in fiche(api, thread)["follow_up"] if event["kind"] == "call_requested"
    )
    record = sales(api, thread, task("callback"))

    publish(api, thread, "C'était une erreur.", {
        "operation": "retract", "target_operation_id": consent["id"],
    })

    result = queue(api)
    callback = by_record(result, record["id"])
    assert callback["status"] == "pending"
    assert callback["priority"] == "undated"
    assert callback["callback_permission"] == {
        "status": "unknown", "blocked": True, "reason": "permission_missing",
    }
    assert result["counts"]["blocked_callbacks"] == 1


def test_unfiltered_assistance_only_thread_skips_ledger_loading(api):
    thread = next(iter(api.owner.threads))
    publish(api, thread, "Appelez-moi pour une Clio.", plan(), car(), fact("model", "Clio", CAR),
            event("call_requested"))
    publish(api, thread, "Merci.")

    with (
        patch.object(service, "load_fiche_entries", wraps=service.load_fiche_entries) as ledger,
        patch.object(service.queries, "owner_models", wraps=service.queries.owner_models) as models,
    ):
        unfiltered = queue(api)
        ledger.assert_not_called()
        models.assert_not_called()
        filtered = queue(api, sales_stage="unassigned")
        ledger.assert_called_once()
        models.assert_not_called()  # A stage filter needs the fiche, but no vehicle lookup.
        assert tuple(ledger.call_args.kwargs["conversation_ids"]) == (thread,)

    assert unfiltered["counts"]["by_type"] == {"assistance": 1}
    assert unfiltered["items"] == filtered["items"]


def test_queue_snapshot_survives_concurrent_completion_and_refresh_sees_it(api):
    thread = next(iter(api.owner.threads))
    record = sales(api, thread, task("follow_up"))
    original_load = service.load_fiche_entries

    def complete_before_reading_ledger(db, **kwargs):
        # This writes and commits on another connection after candidate selection.
        sales(api, thread, task("follow_up", "completed"), record["id"],
              revision=record["revision"])
        return original_load(db, **kwargs)

    with patch.object(service, "load_fiche_entries", side_effect=complete_before_reading_ledger):
        snapshot = queue(api)

    assert snapshot["counts"]["total"] == 1
    assert by_record(snapshot, record["id"])["navigation"]["revision"] == record["revision"]
    refreshed = queue(api)
    assert refreshed["items"] == [] and refreshed["counts"]["total"] == 0
