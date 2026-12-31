"""Projection storage, invalidation, recovery and authoritative parity on PostgreSQL."""

import json
import subprocess
import sys
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import delete, literal, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.commercial import refresh, service
from app.commercial.models import CommercialProjection
from app.commercial.refresh_queries import enqueue
from app.commercial.schemas import ActionFilters
from app.conversations.models import Conversation, Message
from app.customer_intelligence.fiche import save_sales_entry
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.sales_schemas import SaveSalesEntry
from app.resource_library.models import VehicleModel
from tests.integration.test_commercial_actions import (
    api,
    by_record,
    fiche,
    label_api,
    publish,
    queue,
    sales,
    set_field,
    task,
)
from tests.integration.test_conversation_assistance import account_threads, resolve
from tests.integration.test_customer_labels import seed_owner
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, plan

__all__ = ["api", "label_api"]


def parity(api, **filters):
    read = queue(api, **filters)
    replay = service.read_actions(
        api.sessions, user_id=api.owner.id, filters=ActionFilters(**filters), use_projections=False,
    ).model_dump(mode="json")
    assert read["items"] == replay["items"]
    assert read["counts"] == replay["counts"]
    return read


def projection(api, thread):
    with api.sessions() as db:
        return db.get(CommercialProjection, (api.owner.id, thread))


def refresh_owner(api, *, limit=50):
    return refresh.refresh_batch(api.sessions, limit=limit, owner=api.owner.id)


def test_warm_stale_and_missing_queue_parity_and_live_catalog(api):
    first, second = account_threads(api).values()
    publish(api, first, "Une Clio, rappelez-moi.", plan(), car(), fact("model", "Clio", CAR),
            event("call_requested"))
    project = fiche(api, first)["opportunities"][0]
    project_id = project["id"]
    vehicle_id = project["vehicles"][0]["id"]
    scope = {"opportunity_id": project_id, "vehicle_id": vehicle_id}
    publish(api, first, "Un devis pour la Clio.", event("quotation_request", {**scope, **NEW_QUOTE}))
    callback = sales(api, first, task("callback", opportunity_id=project_id))
    sales(api, second, task("await_information"))
    model_id = uuid4()
    with api.sessions.begin() as db:
        db.add(VehicleModel(id=model_id, user_id=api.owner.id, make="Renault", model="Clio"))
    before = parity(api, model_id=model_id, sales_stage="unassigned")
    assert before["counts"]["total"] == 3
    assert refresh_owner(api) == 2
    unchanged = projection(api, second).generation
    token = projection(api, first).generation

    with patch.object(service, "load_fiche_entries", side_effect=AssertionError("warm replay")):
        warm = queue(api, model_id=model_id, sales_stage="unassigned")
        page = queue(api, limit=2)
        later = queue(api, cursor=page["next_cursor"], limit=2)
        assert page["counts"] == later["counts"]
        assert len({item["id"] for item in page["items"] + later["items"]}) == 4
        with api.sessions.begin() as db:
            db.get(VehicleModel, model_id).model = "Megane"
        assert queue(api, model_id=model_id)["counts"]["total"] == 0
    assert warm["items"] == before["items"]
    assert warm["counts"] == before["counts"]
    assert projection(api, first).generation == token

    # Consent and manual edits invalidate the fiche; a warm unrelated thread is not replayed.
    publish(api, first, "Ne m’appelez pas.", event("call_refused"))
    set_field(api, first, f"opportunity:{project_id}:sales_stage", action="set", value="qualified")
    assert projection(api, first).built_generation != projection(api, first).generation
    with patch.object(service, "load_fiche_entries", wraps=service.load_fiche_entries) as load:
        stale = queue(api)
        assert load.call_args.kwargs["conversation_ids"] == (first,)
    assert by_record(stale, callback["id"])["callback_permission"]["blocked"] is True
    assert queue(api, sales_stage="qualified")["counts"]["total"] == 3
    assert refresh_owner(api) == 1
    assert projection(api, second).generation == unchanged
    assert parity(api)["items"] == stale["items"]

    # Assistance is a live join; resolving it need not rebuild the fiche.
    assistance = next(item for item in stale["items"] if item["action_type"] == "assistance")
    token = projection(api, first).generation
    assert resolve(api, first, assistance["navigation"]["revision"]).status_code == 200
    assert projection(api, first).generation == token
    assert parity(api)["counts"]["total"] == 3

    # Projection deletion and authoritative sales-record deletion both recover exactly.
    with api.sessions.begin() as db:
        db.execute(delete(CommercialProjection).where(CommercialProjection.conversation_id == first))
    assert parity(api)["counts"]["total"] == 3
    assert refresh_owner(api) == 1
    with api.sessions.begin() as db:
        db.execute(delete(IntelligenceEntry).where(IntelligenceEntry.conversation_id == second))
    assert parity(api)["counts"]["total"] == 2
    assert refresh_owner(api) == 1
    assert parity(api)["counts"]["total"] == 2
    assert queue(api, account_id=api.other.accounts[0])["counts"]["total"] == 0
    with api.sessions.begin() as db:
        db.execute(delete(Conversation).where(Conversation.id == second))
    assert projection(api, second) is None
    assert parity(api)["counts"]["total"] == 2


def test_delivery_reversal_invalidates_without_advancing_fiche_revision(api):
    thread = next(iter(api.owner.threads))
    publish(api, thread, "Je voudrais un devis.", plan(),
            event("quotation_request", {**PLAN, **NEW_QUOTE}))
    quote = next(item for item in queue(api)["items"] if item["action_type"] == "quotation_request")
    receipt = publish(api, thread, "Voici le devis.", event("quotation_delivered", {
        "opportunity_id": quote["project"]["id"], "quotation_id": quote["navigation"]["record_id"],
    }), outbound=True)
    refresh_owner(api)
    previous = projection(api, thread)
    assert "quotation_request" not in queue(api)["counts"]["by_type"]

    with pytest.raises(RuntimeError, match="roll back"), api.sessions.begin() as db:
        db.execute(update(Message).where(Message.id == receipt).values(status="failed"))
        raise RuntimeError("roll back")
    assert projection(api, thread).generation == previous.generation
    assert "quotation_request" not in queue(api)["counts"]["by_type"]

    with api.sessions.begin() as db:
        db.execute(update(Message).where(Message.id == receipt).values(status="failed"))

    pending = projection(api, thread)
    assert pending.generation != previous.generation
    assert pending.payload["revision"] == previous.payload["revision"]
    assert parity(api)["counts"]["by_type"]["quotation_request"] == 1
    refresh_owner(api)
    assert parity(api)["counts"]["by_type"]["quotation_request"] == 1
    with api.sessions.begin() as db:
        db.execute(update(Message).where(Message.id == receipt).values(status="delivered"))
    assert projection(api, thread).built_generation != projection(api, thread).generation
    assert "quotation_request" not in parity(api)["counts"]["by_type"]


def test_archiving_and_deleting_catalog_identity_take_effect_without_replay(api):
    first, second = account_threads(api).values()
    model_id = uuid4()
    with api.sessions.begin() as db:
        db.add(VehicleModel(id=model_id, user_id=api.owner.id, make="Renault", model="Clio"))
    for thread, catalog in ((first, {"catalog_vehicle_id": str(model_id)}), (second, {})):
        publish(api, thread, "Une Clio.", plan(), car(), fact("model", "Clio", {**CAR, **catalog}))
        project_id = fiche(api, thread)["opportunities"][0]["id"]
        sales(api, thread, task("follow_up", opportunity_id=project_id))
    refresh_owner(api)
    assert parity(api, model_id=model_id)["counts"]["total"] == 2
    before = [projection(api, thread).generation for thread in (first, second)]

    with patch.object(service, "load_fiche_entries", side_effect=AssertionError("catalog replay")):
        with api.sessions.begin() as db:
            db.get(VehicleModel, model_id).archived = True
        archived = queue(api, model_id=model_id)["items"]
        assert [item["conversation_id"] for item in archived] == [str(first)]
        with api.sessions.begin() as db:
            db.delete(db.get(VehicleModel, model_id))
        assert queue(api, model_id=model_id)["items"] == []
    assert [projection(api, thread).generation for thread in (first, second)] == before
    assert parity(api)["counts"]["total"] == 2


def test_concurrent_source_change_rejects_old_publication(api, monkeypatch):
    thread = next(iter(api.owner.threads))
    record = sales(api, thread, task("follow_up"))
    original = refresh.build_fiche_facts
    changed = False

    def update_during_refresh(conversation_id, entries):
        nonlocal changed
        result = original(conversation_id, entries)
        if conversation_id == thread and not changed:
            changed = True
            sales(api, thread, task("follow_up", "completed"), record["id"],
                  revision=record["revision"])
        return result

    with monkeypatch.context() as patcher:
        patcher.setattr(refresh, "build_fiche_facts", update_during_refresh)
        refresh_owner(api)
    assert changed
    assert projection(api, thread).built_generation != projection(api, thread).generation
    assert parity(api)["counts"]["total"] == 0
    refresh_owner(api)
    assert projection(api, thread).built_generation == projection(api, thread).generation
    assert parity(api)["items"] == []


def test_bounded_backfill_failure_and_recovery_leave_sources_intact(api):
    first, second = account_threads(api).values()
    record = sales(api, first, task("follow_up"))
    with patch.object(refresh, "build_fiche_facts", side_effect=ValueError("synthetic failure")):
        assert refresh_owner(api, limit=1) == 1
    failed = projection(api, first)
    assert failed.payload is None
    assert failed.refresh_after is not None
    assert by_record(parity(api), record["id"])["status"] == "pending"

    # An interrupted run needs no in-memory cursor to resume; a retry/rebuild uses the same rows.
    assert refresh_owner(api, limit=1) == 1
    assert projection(api, second).payload["actions"] == []
    with api.sessions.begin() as db:
        assert enqueue(db, api.owner.id, first)
        assert enqueue(db, api.owner.id, second)
        assert not enqueue(db, api.other.id, first)
    assert refresh.refresh_batch(api.sessions, owner=api.owner.id, conversation_id=first) == 1
    assert projection(api, second).built_generation != projection(api, second).generation
    assert refresh_owner(api, limit=1) == 1
    assert refresh_owner(api, limit=1) == 0
    assert by_record(parity(api), record["id"])["status"] == "pending"


def test_warm_priority_changes_with_casablanca_midnight_without_refresh(api):
    thread = next(iter(api.owner.threads))
    record = sales(api, thread, task("follow_up", "scheduled", due_at="2026-04-01T23:05Z"))
    refresh_owner(api)
    generation = projection(api, thread).generation
    for now, expected in (
        ("2026-04-01T22:59Z", "upcoming"), ("2026-04-01T23:00Z", "today"),
        ("2026-04-01T23:05Z", "today"), ("2026-04-01T23:06Z", "overdue"),
    ):
        clock = select(literal(datetime.fromisoformat(now)))
        with patch.object(service, "select", return_value=clock):
            page = parity(api)
        assert by_record(page, record["id"])["priority"] == expected
        assert page["counts"]["by_priority"][expected] == 1
    assert projection(api, thread).generation == generation


def test_projection_publish_failure_cannot_change_authoritative_records(api):
    thread = next(iter(api.owner.threads))
    record = sales(api, thread, task("follow_up"))
    with patch.object(refresh, "PUBLISH", text("SELECT 1/0")), pytest.raises(SQLAlchemyError):
        refresh_owner(api)
    assert projection(api, thread).payload is None
    assert by_record(parity(api), record["id"])["status"] == "pending"
    assert refresh_owner(api) == 2
    assert projection(api, thread).payload["revision"] == record["revision"]


def test_migration_backfills_existing_sources_and_survives_a_fresh_process(postgres_at):
    with postgres_at("f18dc86a502e") as (engine, config):
        sessions = sessionmaker(bind=engine)
        owner = seed_owner(sessions)
        thread = next(iter(owner.threads))
        save_sales_entry(
            sessions, user_id=owner.id, conversation_id=thread,
            request=SaveSalesEntry.model_validate({"expected_revision": 0, "entry": task("follow_up")}),
        )
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
            command.check(config)
        with sessions() as db:
            assert db.scalar(select(CommercialProjection).limit(1)) is None
        cold = service.read_actions(sessions, user_id=owner.id, filters=ActionFilters())
        assert refresh.refresh_batch(sessions, limit=1, owner=owner.id) == 1
        # Continue after the first bounded run using a fresh process with no in-memory cache.
        script = """
import json, sys
from uuid import UUID
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.commercial import service
from app.commercial.refresh import refresh_batch
from app.commercial.schemas import ActionFilters
args = json.load(sys.stdin)
sessions = sessionmaker(bind=create_engine(args["url"]))
owner = UUID(args["owner"])
assert refresh_batch(sessions, limit=1, owner=owner) == 1
with patch.object(service, "load_fiche_entries", side_effect=AssertionError("restart replay")):
    result = service.read_actions(sessions, user_id=owner, filters=ActionFilters())
print(result.model_dump_json(exclude={"as_of"}))
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            input=json.dumps({"url": engine.url.render_as_string(hide_password=False),
                              "owner": str(owner.id)}),
            check=True, capture_output=True, text=True, timeout=30,
        )
        assert json.loads(result.stdout) == cold.model_dump(mode="json", exclude={"as_of"})

        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.downgrade(config, "f18dc86a502e")
            command.upgrade(config, "head")
            command.check(config)
        after = service.read_actions(sessions, user_id=owner.id, filters=ActionFilters())
        assert after.model_dump(mode="json", exclude={"as_of"}) == cold.model_dump(
            mode="json", exclude={"as_of"},
        )
