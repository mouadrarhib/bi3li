from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.auth.dependencies import get_auth_settings, get_current_user
from app.auth.schemas import UserProfile
from app.conversations.models import Conversation
from app.core.config import AuthSettings
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.schemas import Message
from app.db.session import get_db, get_session_factory
from app.main import app
from app.whatsapp.models import WhatsAppAccount
from tests.unit.customer_intelligence.wire import (
    NEW_QUOTE,
    PLAN,
    car,
    encode,
    event,
    fact,
    mad,
    plan,
)


def source(handle, text, **changes):
    return Message(
        source_message_id=handle,
        text=text,
        speaker=changes.pop("speaker", "customer"),
        source_part=changes.pop("source_part", "text"),
        revision=changes.pop("revision", 1),
        **changes,
    )


def submit(inbox, message, *items):
    return inbox.submit(message, encode(message, *items)).keys


def field(fields, name):
    return next(item for item in fields if item["field"] == name)


@pytest.fixture
def api(analysis):
    user = UserProfile(id=analysis.user_id, email="fixture@example.org", full_name="Fixture")
    with patch.dict(
        app.dependency_overrides,
        {get_current_user: lambda: user, get_session_factory: lambda: analysis.sessions},
    ):
        # Do not start the application lifespan or its workers.
        client = TestClient(app)
        yield client
        client.close()


def get_fiche(api, inbox, status=200):
    response = api.get(f"/api/v1/conversations/{inbox.conversation_id}/fiche")
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_fiche_separates_same_contact_by_account_and_hides_foreign_conversation(
    analysis, new_inbox, api
):
    with analysis.sessions.begin() as db:
        original = db.get(Conversation, analysis.conversation_id)
        account = WhatsAppAccount(
            user_id=analysis.user_id, phone_number_id=uuid4().hex,
            phone_number="0", waba_id=uuid4().hex, is_active=False,
        )
        db.add(account)
        db.flush()
        second_id, account_id = uuid4(), account.id
        db.add(Conversation(
            id=second_id, user_id=analysis.user_id, whatsapp_account_id=account_id,
            contact_id=original.contact_id,
        ))
    second = type(analysis)(analysis.sessions, analysis.user_id, second_id)
    foreign = new_inbox()
    submit(analysis, source("one", "J'habite à Fès."), fact("city", "Fès"))
    submit(second, source("one", "J'habite à Salé."), fact("city", "Salé"))

    first_fiche = get_fiche(api, analysis)
    second_fiche = get_fiche(api, second)

    assert first_fiche["contact"] == second_fiche["contact"]
    assert second_fiche["whatsapp_account_id"] == str(account_id)
    assert first_fiche["whatsapp_account_id"] != second_fiche["whatsapp_account_id"]
    assert field(first_fiche["profile"], "city")["value"] == "Fès"
    assert field(second_fiche["profile"], "city")["value"] == "Salé"
    assert field(first_fiche["profile"], "city")["id"] != field(second_fiche["profile"], "city")["id"]
    assert get_fiche(api, foreign, 404) == {"detail": "Conversation not found"}


def test_fiche_reloads_scoped_terms_events_and_history(analysis, api):
    parent = {"opportunity_id": {"local": "plan"}}
    clio = {**parent, "vehicle_id": {"local": "clio"}}
    sandero = {**parent, "vehicle_id": {"local": "sandero"}}
    first = source("first", "Clio ou Sandero. Budget 120000 DH, apport Clio 30000 DH.")
    keys = submit(
        analysis, first, plan(), car(operation_id="clio"),
        car(operation_id="sandero", evidence_start=8, evidence="Sandero"),
        fact("model", "Clio", clio), fact("model", "Sandero", sandero),
        fact("budget_max", 120000, {**parent, **mad("first")}),
        fact("down_payment", 30000, {**clio, **mad("first")}),
        fact("interest_level", "medium", sandero, basis="inferred"),
    )
    submit(analysis, source("second", "Autre achat : je paie comptant."),
           plan(), fact("payment_method", "cash", PLAN))
    clio = {"opportunity_id": keys["plan"], "vehicle_id": keys["clio"]}
    question = submit(
        analysis, source("question", "Quel délai ?"),
        event("unanswered_question", {**clio, "content": "Délai ?"}, modality="question"),
    )["op0"]
    submit(
        analysis, source("sales", "Livraison mardi.", speaker="salesperson"),
        {"operation": "resolve_event", "target_operation_id": question, "resolution": "answered"},
    )
    open_question = submit(
        analysis, source("question2", "Quelle garantie ?"),
        event("unanswered_question", {**clio, "content": "Garantie ?"}, modality="question"),
    )["op0"]
    submit(
        analysis, source("progress", "Je suis prêt. Donnez-moi un devis. Appelez-moi."),
        event("ready_to_purchase", clio), event("call_requested"),
        event("quotation_request", {**clio, **NEW_QUOTE}),
    )
    submit(
        analysis, source("appointment", "D'accord pour le rendez-vous."),
        event("agreed_appointment", {**clio, "appointment_action": "meeting"}),
    )
    # The public path must not read or serialize the private evaluation diagnostics.
    with analysis.sessions.begin() as db:
        db.execute(
            update(IntelligenceEntry)
            .where(IntelligenceEntry.conversation_id == analysis.conversation_id)
            .values(reference_audit={"raw_json": "PRIVATE_COMPLETION", "changes": []})
        )

    fiche = get_fiche(api, analysis)

    assert fiche == get_fiche(api, analysis)  # Fresh transaction and connection on each GET.
    original, other = fiche["opportunities"]
    assert len(original["vehicles"]) == 2 and other["vehicles"] == []
    budget = field(original["financing"], "budget_max")
    assert budget["value"] == 120000 and budget["owner"]["id"] == original["id"]
    assert budget["currency"] == "MAD"
    vehicles = {item["id"]: item for item in original["vehicles"]}
    selected, alternative = vehicles[keys["clio"]], vehicles[keys["sandero"]]
    deposit = field(selected["financing"], "down_payment")
    assert deposit["value"] == 30000
    assert deposit["owner"] == {
        "kind": "vehicle", "id": selected["id"], "opportunity_id": original["id"],
    }
    assert deposit["evidence"]["timestamp"]
    assert deposit["evidence"]["excerpt"] == first.text
    assert deposit["evidence"]["part"] == "text" and deposit["evidence"]["revision"] == 1
    assert field(alternative["financing"], "down_payment")["status"] == "unknown"
    assert field(selected["financing"], "budget_max")["status"] == "unknown"
    assert field(alternative["fields"], "interest_level")["status"] == "inferred"
    assert field(other["financing"], "payment_method")["value"] == "cash"
    assert field(other["financing"], "budget_max")["status"] == "unknown"
    assert [item["kind"] for item in fiche["qualification"]] == ["ready_to_purchase"]
    assert [item["kind"] for item in fiche["sales_progress"]] == ["agreed_appointment"]
    assert [item["kind"] for item in fiche["follow_up"]] == ["call_requested"]
    assert fiche["quotations"][0]["status"] == "open"
    assert fiche["quotations"][0]["owner"]["id"] == selected["id"]
    assert [item["id"] for item in fiche["unanswered_questions"]] == [open_question]
    history = {item["id"]: item for item in fiche["history"]}
    assert history[question]["status"] == "historical"
    answered = next(item for item in history.values() if item["resolution"] == "answered")
    assert answered["target_id"] == question and answered["owner"] == deposit["owner"]
    assert "PRIVATE_COMPLETION" not in str(fiche)
    with analysis.sessions.begin() as db:
        assert len(db.scalars(select(IntelligenceEntry).where(
            IntelligenceEntry.conversation_id == analysis.conversation_id
        )).all()) == 7

    submit(analysis, source("withdraw", "Je ne veux plus de Clio."),
           event("no_longer_interested", clio))
    updated = get_fiche(api, analysis)
    vehicles = {item["id"]: item for item in updated["opportunities"][0]["vehicles"]}
    assert field(vehicles[keys["clio"]]["financing"], "down_payment")["status"] == "historical"
    assert field(vehicles[keys["sandero"]]["fields"], "model")["status"] == "explicit"
    assert field(updated["opportunities"][0]["financing"], "budget_max")["status"] == "explicit"
    assert updated["unanswered_questions"] == []
    assert updated["quotations"][0]["historical"] is True


def test_fiche_distinguishes_conflict_correction_retraction_transcript_and_manual_clear(
    analysis, api
):
    initial = submit(analysis, source("old", "Fès"), fact("city", "Fès"))["op0"]
    conflict = submit(analysis, source("conflict", "Salé"), fact("city", "Salé"))["op0"]
    disputed = field(get_fiche(api, analysis)["profile"], "city")
    assert disputed["status"] == "disputed" and disputed["value"] == "Fès"
    assert disputed["conflicting_observation_ids"] == [conflict]

    corrected = submit(
        analysis, source("correction", "En fait, Rabat."),
        fact("city", "Rabat", operation="correct_fact", target_operation_id=initial),
    )["op0"]
    fixed = get_fiche(api, analysis)
    assert field(fixed["profile"], "city")["status"] == "disputed"
    assert field(fixed["profile"], "city")["value"] == "Fès"
    assert field(fixed["profile"], "city")["conflicting_observation_ids"] == [conflict, corrected]
    assert field(fixed["profile"], "city")["id"] == disputed["id"]
    history = {item["id"]: item for item in fixed["history"]}
    assert history[initial]["status"] == "explicit"
    assert history[conflict]["status"] == history[corrected]["status"] == "disputed"
    assert history[corrected]["target_id"] == initial

    transcript = source("voice", "Je suis mécanicien.", source_part="voice_transcript")
    first = submit(analysis, transcript, fact("profession", "mécanicien"))["op0"]
    revised = transcript.model_copy(update={"text": "Je suis ingénieur.", "revision": 2})
    second = submit(analysis, revised, fact("profession", "ingénieur"))["op0"]
    current = field(get_fiche(api, analysis)["profile"], "profession")
    assert current["observation_id"] == second and current["value"] == "ingénieur"
    assert current["evidence"]["revision"] == 2

    retract = submit(
        analysis, source("remove", "C'était une erreur."),
        {"operation": "retract", "target_operation_id": second},
    )["op0"]
    analysis.set_manual_city(None)
    fiche = get_fiche(api, analysis)

    assert field(fiche["profile"], "profession")["status"] == "unknown"
    assert field(fiche["profile"], "first_name")["evidence"] is None
    city = field(fiche["profile"], "city")
    assert city["status"] == "manual_override" and city["value"] is None
    assert city["recorded_at"] and city["evidence"] is None
    history = {item["id"]: item for item in fiche["history"]}
    assert history[first]["status"] == history[second]["status"] == "historical"
    assert history[first]["evidence"]["part"] == "voice_transcript"
    assert history[first]["evidence"]["revision"] == 1
    assert history[first]["evidence"]["message_id"] == history[second]["evidence"]["message_id"]
    assert history[second]["retracted_by"] == retract
    assert history[city["observation_id"]]["action"] == "manual_city"


def test_fiche_requires_authentication(analysis):
    def isolated_db():
        with analysis.sessions() as db:
            yield db

    with patch.dict(app.dependency_overrides, {
        get_db: isolated_db, get_auth_settings: lambda: AuthSettings(_env_file=None),
    }):
        api = TestClient(app)
        try:
            assert get_fiche(api, analysis, 401) == {"detail": "Authentication required"}
        finally:
            api.close()


def field_url(inbox, field_id):
    return f"/api/v1/conversations/{inbox.conversation_id}/fiche/fields/{field_id}"


def edit(api, inbox, field_id, revision, action, status=200, **payload):
    response = api.patch(
        field_url(inbox, field_id),
        json={"expected_revision": revision, "action": action, **payload},
    )
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_manual_override_clear_unlock_preserves_ai_corrections(analysis, api):
    first = submit(analysis, source("before", "Fès"), fact("city", "Fès"))["op0"]
    fiche = get_fiche(api, analysis)
    city = field(fiche["profile"], "city")
    field_id = city["id"]
    edited = edit(api, analysis, field_id, fiche["revision"], "set",
                  value="Agadir", reason="Reviewed by the salesperson")
    assert edited["current"]["value"] == "Agadir"
    assert edited["current"]["locked"] and edited["current"]["evidence"] is None
    assert edited["current"]["intelligence"]["value"] == "Fès"
    locked = edited["history"][-1]
    assert locked["actor_id"] == str(analysis.user_id) and locked["recorded_at"]
    assert locked["reason"] == "Reviewed by the salesperson" and locked["locked"]
    assert locked["previous"]["value"] == "Fès" and locked["result"]["value"] == "Agadir"
    assert locked["previous"]["observation_id"] == first
    assert locked["was_locked"] is False

    corrected = submit(analysis, source("later", "Correction : Rabat."), fact(
        "city", "Rabat", operation="correct_fact", target_operation_id=first,
    ))["op0"]
    # The salesperson annotation does not become a V2 claim or change its readers.
    assert analysis.state.city.value == "Rabat"
    reloaded = api.get(field_url(analysis, field_id) + "/history").json()
    assert reloaded["current"]["value"] == "Agadir"
    assert reloaded["current"]["conflicting_observation_ids"] == [corrected]
    assert reloaded["current"]["intelligence"]["evidence"]["excerpt"] == "Correction : Rabat."
    correction = reloaded["history"][-1]
    assert correction["previous"]["value"] == "Fès" and correction["result"]["value"] == "Rabat"
    assert correction["actor_id"] is None and correction["evidence"]["speaker"] == "customer"

    cleared = edit(api, analysis, field_id, reloaded["revision"], "clear")
    assert cleared["current"]["value"] is None and cleared["current"]["locked"] is True
    assert cleared["history"][-1]["action"] == "manual_clear"
    assert cleared["history"][-1]["previous"]["value"] == "Agadir"
    assert cleared["history"][-1]["was_locked"] is True
    latest = submit(analysis, source("moved", "Maintenant à Salé."), fact(
        "city", "Salé", operation="correct_fact", target_operation_id=corrected,
    ))["op0"]
    edit(api, analysis, field_id, cleared["revision"], "unlock", 409)
    refreshed = api.get(field_url(analysis, field_id) + "/history").json()
    assert refreshed["current"]["value"] is None and refreshed["current"]["locked"]
    assert refreshed["current"]["conflicting_observation_ids"] == [corrected, latest]
    unlocked = edit(api, analysis, field_id, refreshed["revision"], "unlock")
    assert unlocked["current"]["value"] == "Fès" and unlocked["current"]["locked"] is False
    assert unlocked["current"]["conflicting_observation_ids"] == [corrected, latest]
    assert unlocked["current"]["observation_id"] == first
    assert unlocked["history"][-1]["action"] == "manual_unlock"
    assert unlocked["history"][-1]["previous"]["observation_id"] == cleared["current"]["observation_id"]
    assert unlocked["history"][-1]["result"]["observation_id"] == first
    assert unlocked["history"][0]["evidence"]["excerpt"] == "Fès"
    assert api.get(field_url(analysis, field_id) + "/history").json() == unlocked


def test_city_review_accepts_only_a_current_city_proposal(analysis, api, new_inbox):
    original = submit(analysis, source("initial", "Fès"), fact("city", "Fès"))["op0"]
    candidate = submit(analysis, source("proposed", "Rabat"),
                       fact("city", "Rabat", operation="correct_fact", target_operation_id=original))["op0"]
    alternative = submit(analysis, source("conflicting", "Tétouan"), fact("city", "Tétouan"))["op0"]
    profession = submit(analysis, source("job", "Mécanicien"), fact("profession", "Mécanicien"))["op0"]
    foreign = new_inbox()
    foreign_city = submit(foreign, source("foreign", "Marrakech"), fact("city", "Marrakech"))["op0"]
    fiche = get_fiche(api, analysis)
    city = field(fiche["profile"], "city")

    assert city["value"] == "Fès" and city["status"] == "disputed"
    assert city["id"] not in fiche["sales"]["summary"]["identity"]
    for invalid in (original, profession, foreign_city):
        edit(api, analysis, city["id"], fiche["revision"], "accept_city", 409, proposal_id=invalid)
    job = field(fiche["profile"], "profession")
    edit(api, analysis, job["id"], fiche["revision"], "reject_city", 422, proposal_id=profession)

    rejected = edit(api, analysis, city["id"], fiche["revision"], "reject_city", proposal_id=alternative)
    assert rejected["current"]["locked"] is False
    assert rejected["current"]["conflicting_observation_ids"] == [candidate]
    assert rejected["history"][-1]["target_id"] == alternative
    edit(api, analysis, city["id"], fiche["revision"], "accept_city", 409, proposal_id=candidate)
    accepted = edit(api, analysis, city["id"], rejected["revision"], "accept_city", proposal_id=candidate)
    assert accepted["current"]["value"] == "Rabat" and accepted["current"]["locked"]
    assert accepted["history"][-1]["target_id"] == candidate
    assert next(change for change in accepted["history"] if change["id"] == candidate)["target_id"] == original
    unlocked = edit(api, analysis, city["id"], accepted["revision"], "unlock")
    assert unlocked["current"]["value"] == "Rabat" and not unlocked["current"]["locked"]
    assert unlocked["current"]["evidence"]["excerpt"] == "Rabat"
    assert not unlocked["current"]["conflicting_observation_ids"]


def test_retracted_city_source_does_not_promote_a_pending_assertion(analysis, api):
    first = submit(analysis, source("first", "Fès"), fact("city", "Fès"))["op0"]
    other = submit(analysis, source("other", "Meknès"), fact("city", "Meknès"))["op0"]
    retract = submit(analysis, source("retract", "Retirez ma première déclaration."),
                     {"operation": "retract", "target_operation_id": first})["op0"]

    fiche = get_fiche(api, analysis)

    city = field(fiche["profile"], "city")
    assert city["value"] is None and city["status"] == "disputed"
    assert city["conflicting_observation_ids"] == [other]
    assert city["id"] not in fiche["sales"]["summary"]["identity"]
    assert next(change for change in fiche["history"] if change["id"] == first)["retracted_by"] == retract


def test_fiche_edit_scopes_financing_stage_and_follow_up_and_blocks_private_fields(
    analysis, new_inbox, api
):
    parent = {"opportunity_id": {"local": "plan"}}
    first = {**parent, "vehicle_id": {"local": "car"}}
    second = {**parent, "vehicle_id": {"local": "alt"}}
    ids = submit(
        analysis, source("buy", "Clio ou Sandero."), plan(), car(),
        car(operation_id="alt", evidence_start=8, evidence="Sandero"),
        fact("model", "Clio", first), fact("model", "Sandero", second),
    )
    fiche = get_fiche(api, analysis)
    opportunity = fiche["opportunities"][0]
    selected = next(item for item in opportunity["vehicles"] if item["id"] == ids["car"])
    foreign = new_inbox()
    deposit = field(selected["financing"], "down_payment")["id"]
    for read_only in (field(fiche["contact"]["fields"], "phone_number"), field(fiche["profile"], "email")):
        edit(api, analysis, read_only["id"], fiche["revision"], "set", 404, value="invalid")
    edit(api, foreign, deposit, fiche["revision"], "set", 404, value=30000)
    assert api.get(field_url(foreign, deposit) + "/history").status_code == 404
    edit(api, analysis, deposit, fiche["revision"], "set", 422, value=True)

    edited = edit(api, analysis, deposit, fiche["revision"], "set", value="30000.50")
    assert edited["current"]["currency"] == "MAD"
    assert edited["current"]["owner"]["id"] == selected["id"]
    assert edited["history"][-1]["result"]["value"] == "30000.50"
    stage = field(opportunity["fields"], "sales_stage")["id"]
    staged = edit(api, analysis, stage, edited["revision"], "set", value="qualified")
    assert staged["current"]["status"] == "manual_override" and staged["current"]["value"] == "qualified"
    follow_up = field(selected["follow_up_fields"], "next_action")["id"]
    edit(api, analysis, follow_up, staged["revision"], "set", value="Review financing by phone")

    reloaded = get_fiche(api, analysis)
    opportunity = reloaded["opportunities"][0]
    alternate = next(item for item in opportunity["vehicles"] if item["id"] == ids["alt"])
    assert field(alternate["follow_up_fields"], "next_action")["status"] == "unknown"
    assert field(alternate["financing"], "down_payment")["status"] == "unknown"
    assert field(opportunity["financing"], "down_payment")["status"] == "unknown"
    assert reloaded["follow_up"] == []


def test_fiche_preserves_vehicle_usage_evidence_and_overrides(analysis, api):
    parent = {"opportunity_id": {"local": "plan"}}
    clio = {**parent, "vehicle_id": {"local": "car"}}
    sandero = {**parent, "vehicle_id": {"local": "alt"}}
    ids = submit(
        analysis, source("fleet", "Clio ou Sandero pour la flotte : Clio pour les livraisons."),
        plan(), car(), car(operation_id="alt", evidence_start=8, evidence="Sandero"),
        fact("model", "Clio", clio, evidence="Clio ou Sandero"),
        fact("model", "Sandero", sandero, evidence="Clio ou Sandero"),
        fact("intended_usage", "flotte", parent, evidence="pour la flotte"),
        fact("intended_usage", "livraisons", clio, evidence="Clio pour les livraisons", operation_id="usage"),
    )
    fiche = get_fiche(api, analysis)
    opportunity = fiche["opportunities"][0]
    vehicles = {vehicle["id"]: vehicle for vehicle in opportunity["vehicles"]}
    selected = field(vehicles[ids["car"]]["fields"], "intended_usage")
    assert selected["owner"] == {
        "kind": "vehicle", "id": ids["car"], "opportunity_id": ids["plan"],
    }
    assert selected["value"] == "livraisons"
    assert selected["evidence"]["excerpt"] == "Clio pour les livraisons"
    assert field(vehicles[ids["alt"]]["fields"], "intended_usage")["status"] == "unknown"
    assert field(opportunity["fields"], "intended_usage")["value"] == "flotte"

    edit(api, analysis, selected["id"], fiche["revision"], "set", value="service technique")
    correction = "Correction : la Clio servira aux visites des clients."
    submit(analysis, source("correction", correction), fact(
        "intended_usage", "visites des clients",
        {"opportunity_id": ids["plan"], "vehicle_id": ids["car"]},
        operation="correct_fact", target_operation_id=ids["usage"],
    ))

    reloaded = get_fiche(api, analysis)
    opportunity = reloaded["opportunities"][0]
    vehicles = {vehicle["id"]: vehicle for vehicle in opportunity["vehicles"]}
    current = field(vehicles[ids["car"]]["fields"], "intended_usage")
    assert current["value"] == "service technique" and current["locked"]
    assert current["intelligence"]["value"] == "visites des clients"
    assert current["intelligence"]["evidence"]["excerpt"] == correction
    assert field(opportunity["fields"], "intended_usage")["value"] == "flotte"
    assert field(vehicles[ids["alt"]]["fields"], "intended_usage")["status"] == "unknown"

    history = api.get(field_url(analysis, selected["id"]) + "/history")
    assert history.status_code == 200
    assert history.json()["current"] == current
    original, override, corrected = history.json()["history"]
    assert original["evidence"]["excerpt"] == selected["evidence"]["excerpt"]
    assert override["action"] == "manual_set" and override["result"]["value"] == current["value"]
    assert corrected["target_id"] == ids["usage"] and corrected["evidence"]["excerpt"] == correction


def test_fiche_rejects_concurrent_edits_from_the_same_revision(analysis, api):
    fiche = get_fiche(api, analysis)
    city = field(fiche["profile"], "city")
    start = Barrier(2)

    def change(value):
        start.wait(timeout=10)
        return api.patch(field_url(analysis, city["id"]), json={
            "expected_revision": fiche["revision"], "action": "set", "value": value,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(change, ["Salé", "Rabat"]))

    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response.json() for response in responses if response.status_code == 200)
    reloaded = api.get(field_url(analysis, city["id"]) + "/history").json()
    assert reloaded == winner
    assert len(reloaded["history"]) == 1


def test_fiche_unlocks_legacy_city_without_erasing_its_receipt(analysis, api):
    first = submit(analysis, source("location", "Salé"), fact("city", "Salé"))["op0"]
    analysis.set_manual_city("Agadir")
    fiche = get_fiche(api, analysis)
    city = field(fiche["profile"], "city")
    assert city["locked"] and city["value"] == "Agadir"

    result = edit(api, analysis, city["id"], fiche["revision"], "unlock")
    assert result["current"]["value"] == "Salé"
    assert result["history"][1]["action"] == "manual_city"
    assert result["history"][1]["actor_id"] is None
    assert analysis.state.city.value == "Salé"
    submit(analysis, source("change", "Rabat"), fact(
        "city", "Rabat", operation="correct_fact", target_operation_id=first
    ))
    assert analysis.state.city.value == "Rabat"


def test_fiche_budget_checks_the_scoped_effective_bounds(analysis, api):
    ids = submit(analysis, source("first", "Budget maximum 90000 DH."),
                 plan(), fact("budget_max", 90000, {**PLAN, **mad("first")}))
    fiche = get_fiche(api, analysis)
    opportunity = fiche["opportunities"][0]
    lower_id = field(opportunity["financing"], "budget_min")["id"]
    edit(api, analysis, lower_id, fiche["revision"], "set", 422, value=100000)
    lower = edit(api, analysis, lower_id, fiche["revision"], "set", value=80000)
    assert lower["current"]["budget_range_conflict"] is False

    # A valid new intelligence value may disagree with the salesperson's other bound.
    submit(analysis, source("changed", "Budget revu : 70000 DH."), fact(
        "budget_max", 70000, {"opportunity_id": ids["plan"], **mad("changed")},
        operation="correct_fact", target_operation_id=ids["op1"],
    ))
    reloaded = get_fiche(api, analysis)
    ranges = reloaded["opportunities"][0]["financing"]
    assert field(ranges, "budget_min")["budget_range_conflict"] is True
    assert field(ranges, "budget_max")["budget_range_conflict"] is True
    assert field(ranges, "budget_min")["value"] == 80000
    assert field(ranges, "budget_max")["value"] == 70000


def test_fiche_edit_requires_trusted_origin_even_for_authenticated_request(analysis):
    def isolated_db():
        with analysis.sessions() as db:
            yield db

    user = UserProfile(id=analysis.user_id, email="fixture@example.org", full_name="Fixture")
    with (
        patch.dict(app.dependency_overrides, {
            get_db: isolated_db,
            get_auth_settings: lambda: AuthSettings(_env_file=None, csrf_trusted_origins=["http://test"]),
            get_session_factory: lambda: analysis.sessions,
        }),
        patch("app.auth.dependencies.authenticate_session", return_value=user),
    ):
        api = TestClient(app)
        try:
            city_id = field(get_fiche(api, analysis)["profile"], "city")["id"]
            url = field_url(analysis, city_id)
            payload = {"expected_revision": 0, "action": "set", "value": "Rabat"}
            assert api.patch(url, json=payload, headers={"Origin": "https://other.test"}).status_code == 403
            assert api.patch(url, json=payload, headers={"Origin": "http://test"}).status_code == 200
        finally:
            api.close()


def test_reported_stage_and_lender_outcome_cannot_become_authoritative(analysis, api):
    initial = source("before", "Prenez 2 Trafic. La banque dit oui, donc pour moi c'est vendu.")
    ids = submit(
        analysis, initial, plan(), car(), fact("model", "Trafic", {**PLAN, "vehicle_id": {"local": "car"}}),
        fact("quantity", 2, {**PLAN, "vehicle_id": {"local": "car"}}),
        fact("sales_stage", "won", PLAN),
        fact("financing_application_status", "approval_reported", PLAN),
    )

    fiche = get_fiche(api, analysis)
    purchase = fiche["opportunities"][0]
    authoritative = field(purchase["fields"], "sales_stage")
    report = field(purchase["fields"], "reported_sales_stage")
    assert authoritative["status"] == "unknown"
    assert report["value"] == "won" and report["evidence"]["speaker"] == "customer"
    assert report["editable"] is False
    assert field(purchase["financing"], "financing_application_status")["value"] == "approval_reported"
    lender = field(purchase["financing"], "lender_decision")
    assert lender["status"] == "unknown"
    edit(api, analysis, lender["id"], fiche["revision"], "set", 422, value="approved")
    eligibility = field(purchase["fields"], "financing_eligibility")
    edit(api, analysis, eligibility["id"], fiche["revision"], "set", 422, value="eligible")
    lender_record = edit(api, analysis, lender["id"], fiche["revision"], "set", value="conditional",
                         verification_reference="Partner decision letter, synthetic reference L-9")
    assert lender_record["current"]["value"] == "conditional"
    assert lender_record["current"]["evidence"] is None
    assert lender_record["history"][-1]["verification_reference"].endswith("L-9")
    assert lender_record["history"][-1]["actor_id"] == str(analysis.user_id)
    staged = edit(api, analysis, authoritative["id"], lender_record["revision"], "set", value="proposal")
    assert staged["current"]["value"] == "proposal"
    assert staged["history"][-1]["previous"]["value"] is None
    unlocked = edit(api, analysis, authoritative["id"], staged["revision"], "unlock")
    assert unlocked["current"]["status"] == "unknown"

    vehicle = purchase["vehicles"][0]
    quantity = field(vehicle["fields"], "quantity")
    edit(api, analysis, quantity["id"], unlocked["revision"], "set", value=4)
    change = source("quantity", "Beddelt rayi, bghit 3 Trafic.")
    quantity_id = submit(analysis, change, fact(
        "quantity", 3, {"opportunity_id": ids["plan"], "vehicle_id": ids["car"]},
        operation="correct_fact", target_operation_id=ids["op3"],
    ))["op0"]
    reloaded = get_fiche(api, analysis)["opportunities"][0]
    locked = field(reloaded["vehicles"][0]["fields"], "quantity")
    assert locked["value"] == 4 and locked["locked"]
    assert locked["intelligence"]["value"] == 3
    assert locked["conflicting_observation_ids"] == [quantity_id]
    assert field(reloaded["fields"], "quantity")["status"] == "unknown"
