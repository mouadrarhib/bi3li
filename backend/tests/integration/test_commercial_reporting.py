"""Verify reporting against authoritative records in isolated PostgreSQL."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update

from app.commercial import reporting, service
from app.commercial.models import CommercialProjection
from app.commercial.refresh import refresh_batch
from app.commercial.schemas import PeriodScope
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.customer_intelligence.models import IntelligenceEntry
from app.resource_library.models import VehicleModel
from tests.integration.test_commercial_actions import (
    api,
    document,
    fiche,
    label_api,
    publish,
    queue,
    sales,
    set_field,
)
from tests.integration.test_conversation_assistance import account_threads, stage
from tests.integration.test_customer_labels import assignment, create
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, plan

__all__ = ["api", "label_api"]
PATH = "/api/v1/commercial/summary"


def report(api, metric=None, **params):
    path = f"{PATH}/{metric}" if metric else PATH
    return api.client.get(path, headers=api.owner.headers, params=params).raise_for_status().json()


def test_summary_dimensions_drilldowns_and_fiche_parity(api):
    threads = account_threads(api)
    first_account, second_account = threads
    first, second = threads.values()
    with api.sessions.begin() as db:
        clio = VehicleModel(id=uuid4(), user_id=api.owner.id, make="Renault", model="Clio")
        sandero = VehicleModel(id=uuid4(), user_id=api.owner.id, make="Dacia", model="Sandero")
        db.add_all([clio, sandero])
        clio_id, sandero_id = clio.id, sandero.id
    publish(
        api, first, "Une Clio et une Sandero.", plan(), car(), fact("model", "Clio", CAR),
        car(operation_id="alternative", evidence="Sandero", evidence_start=16),
        fact("model", "Sandero", {**PLAN, "vehicle_id": {"local": "alternative"}}),
        fact("payment_method", "cash", PLAN), fact("payment_method", "leasing", CAR),
        fact("sales_stage", "won", PLAN), event("quotation_request", {**CAR, **NEW_QUOTE}),
    )
    publish(api, first, "Une Clio également.", plan(), car(), fact("model", "Clio", CAR))
    publish(api, second, "Je voudrais un devis.", plan(), event("quotation_request", {**PLAN, **NEW_QUOTE}))
    docs = [sales(api, first, document("requested")), sales(api, second, document("requested"))]
    sales(api, second, document("received"), docs[1]["id"])
    record = fiche(api, first)
    project, second_project = record["opportunities"]
    project_id, second_project_id = project["id"], second_project["id"]
    set_field(api, first, f"opportunity:{project_id}:sales_stage", action="set", value="qualified")
    set_field(api, first, f"opportunity:{second_project_id}:sales_stage", action="set", value="proposal")
    label = create(api, "Crédit")
    api.client.put(assignment(api.owner.contact, label["id"]), headers=api.owner.headers).raise_for_status()

    cold = report(api, period="last_7_days")
    assert cold["activity"] == {
        "new_customers": 1, "active_conversations": 2, "outcomes": {"won": 0, "lost": 0},
    }
    current = cold["current"]
    assert (current["assistance_customers"], current["assistance_conversations"]) == (1, 2)
    assert (current["unread_messages"], current["unread_conversations"]) == (3, 2)
    assert current["pending_quotations"] == 2
    assert current["documents"] == {"requested": 1, "received": 1}
    assert current["payment_methods"] == {
        "cash": 0, "financing": 0, "leasing": 0, "other": 0, "mixed": 1, "unspecified": 2,
    }
    assert current["sales_stages"] == {
        "new": 0, "qualified": 1, "test_drive": 0, "proposal": 1, "negotiation": 0, "unassigned": 1,
    }
    assert {v["bucket"]: v["count"] for v in current["vehicle_interests"]} == {
        f"model:{clio_id}": 2, f"model:{sandero_id}": 1,
    }
    assert report(api, "documents", bucket="received")["items"][0]["record_id"] == docs[1]["id"]
    detail = report(api, "payment_methods", bucket="mixed")
    assert detail["total"] == 1 and detail["items"][0]["project_id"] == project_id
    assert report(api, model_id=sandero_id, sales_stage="proposal")["current"]["payment_methods"]["mixed"] == 0
    assert report(api, model_id=sandero_id, sales_stage="qualified")["current"]["payment_methods"]["mixed"] == 1
    assert report(api, label_id=label["id"], account_id=first_account)["activity"]["new_customers"] == 1
    assert report(api, label_id=label["id"], account_id=second_account)["activity"]["new_customers"] == 1
    assert report(api, account_id=api.other.accounts[0])["current"]["assistance_customers"] == 0
    assert report(api, period="custom", start_date="2000-01-01", end_date="2000-01-03")["current"] == current

    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    with patch.object(service, "load_fiche_entries", side_effect=AssertionError("warm replay")):
        assert report(api)["current"] == current
        page = report(api, "vehicle_interests", bucket=f"model:{clio_id}", limit=1)
        after = report(api, "vehicle_interests", bucket=f"model:{clio_id}", cursor=page["next_cursor"])
        assert page["total"] == after["total"] == 2
        assert {item["project_id"] for item in page["items"] + after["items"]} == {project_id, second_project_id}
        assert api.client.get(f"{PATH}/vehicle_interests", headers=api.owner.headers, params={
            "bucket": f"model:{sandero_id}", "cursor": page["next_cursor"],
        }).status_code == 422

    # Lock both vehicle overrides empty; the shared plan cash method must not be used.
    for vehicle in project["vehicles"]:
        set_field(api, first, f"vehicle:{vehicle['id']}:payment_method", action="clear")
    manual = fiche(api, first)["opportunities"][0]
    assert all(next(field for field in vehicle["financing"] if field["field"] == "payment_method")["locked"]
               for vehicle in manual["vehicles"])
    revised = report(api)["current"]
    assert revised["payment_methods"]["unspecified"] == 3
    replay = reporting.read_summary(
        api.sessions, user_id=api.owner.id, filters=PeriodScope(), use_projections=False,
    )
    assert revised == replay.current.model_dump(mode="json")
    withdrawn = next(vehicle for vehicle in project["vehicles"] if any(
        field["field"] == "model" and field["value"] == "Clio" for field in vehicle["fields"]
    ))
    publish(api, first, "Je ne veux plus de la première Clio.", event("no_longer_interested", {
        "opportunity_id": project_id, "vehicle_id": withdrawn["id"],
    }))
    assert next(quote for quote in fiche(api, first)["quotations"])["historical"] is True
    remaining = report(api, "vehicle_interests", bucket=f"model:{clio_id}")
    assert remaining["total"] == 1 and remaining["items"][0]["project_id"] == second_project_id
    assert report(api)["current"]["pending_quotations"] == 1


def test_outcome_at_cutoff_repeated_edits_and_concurrent_reopening(api, monkeypatch):
    first = next(iter(account_threads(api).values()))
    publish(api, first, "Une Clio.", plan(), car(), fact("model", "Clio", CAR))
    project_id = fiche(api, first)["opportunities"][0]["id"]
    field_id = f"opportunity:{project_id}:sales_stage"
    casablanca = ZoneInfo("Africa/Casablanca")
    today = datetime.now(casablanca).date()
    start_day = today - timedelta(days=3)
    days = [start_day, start_day + timedelta(days=1)]
    for day in days:
        set_field(api, first, field_id, action="set", value="won")
        with api.sessions.begin() as db:
            latest = select(func.max(IntelligenceEntry.position)).where(IntelligenceEntry.conversation_id == first)
            db.execute(update(IntelligenceEntry).where(
                IntelligenceEntry.conversation_id == first, IntelligenceEntry.position == latest.scalar_subquery(),
            ).values(created_at=datetime(day.year, day.month, day.day, 12, tzinfo=casablanca)))
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    first_day = {"period": "custom", "start_date": days[0], "end_date": days[0]}
    repeated_day = {"period": "custom", "start_date": days[1], "end_date": days[1]}
    assert report(api, **first_day)["activity"]["outcomes"] == {"won": 1, "lost": 0}
    assert report(api, **repeated_day)["activity"]["outcomes"]["won"] == 0
    assert report(api, "outcomes", bucket="won", **first_day)["items"][0]["project_id"] == project_id
    assert report(api)["current"]["payment_methods"]["unspecified"] == 0

    original = reporting.queries.owner_models

    def reopen(db, owner):
        monkeypatch.setattr(reporting.queries, "owner_models", original)
        set_field(api, first, field_id, action="unlock")
        return original(db, owner)

    monkeypatch.setattr(reporting.queries, "owner_models", reopen)
    before = report(api)
    after = report(api)
    assert before["activity"]["outcomes"]["won"] == 1
    assert after["activity"]["outcomes"]["won"] == 0
    assert after["current"]["sales_stages"]["unassigned"] == 1
    assert report(api, sales_stage="won", **first_day)["activity"]["outcomes"]["won"] == 1
    set_field(api, first, field_id, action="set", value="lost")
    assert report(api)["activity"]["outcomes"] == {"won": 0, "lost": 1}
    assert report(api, **first_day)["activity"]["outcomes"]["won"] == 1


def test_local_midnight_active_delivery_and_v1_projection_rebuild(api):
    threads = account_threads(api)
    first_account = next(iter(threads))
    first, second = threads.values()
    day = datetime(2026, 1, 7, tzinfo=ZoneInfo("Africa/Casablanca"))
    inside = stage(api, first, "Message livré", outbound=True)
    failure = stage(api, second, "Message non livré", outbound=True)
    excluded_end = stage(api, second, "Jour suivant")
    with api.sessions.begin() as db:
        db.execute(update(Message).where(Message.id.in_([inside, failure])).values(message_timestamp=day))
        db.execute(update(Message).where(Message.id == failure).values(status="failed"))
        db.execute(update(Message).where(Message.id == excluded_end).values(
            message_timestamp=day + timedelta(days=1),
        ))
        db.execute(update(Contact).where(Contact.id == api.owner.contact).values(
            created_at=day.astimezone(UTC) - timedelta(microseconds=1),
        ))
        db.execute(update(Conversation).where(Conversation.id == first).values(created_at=day))
    period = {"period": "custom", "start_date": day.date(), "end_date": day.date()}
    assert report(api, **period)["activity"] == {
        "new_customers": 0, "active_conversations": 1, "outcomes": {"won": 0, "lost": 0},
    }
    assert report(api, **period, account_id=first_account)["activity"]["new_customers"] == 1
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    with api.sessions.begin() as db:
        db.execute(update(CommercialProjection).where(CommercialProjection.user_id == api.owner.id).values(format=1))
    with patch.object(service, "load_fiche_entries", side_effect=AssertionError("queue during format upgrade")):
        assert queue(api)["counts"]["total"] == 0
    assert report(api, **period)["activity"]["active_conversations"] == 1
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    assert refresh_batch(api.sessions, owner=api.owner.id) == 0
    assert api.client.get(PATH).status_code == 401
