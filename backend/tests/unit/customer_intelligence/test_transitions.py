"""State-machine checks using explicit references, deliberately opaque source text."""

import pytest

from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.service import ConversationAnalysis
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, mad, plan


@pytest.fixture
def analysis():
    return ConversationAnalysis("thread")


@pytest.fixture
def submit(analysis, customer, output):
    def send(mid, *ops, text="…", **metadata):
        message = customer(text, str(mid), **metadata)
        return analysis.submit(message, output(message, *ops))

    return send


def revision(name, key, **changes):
    return {"operation": name, "target_operation_id": key, **changes}


def test_revisions_must_target_the_current_field_of_the_same_owner(analysis, submit):
    first = submit(
        1,
        plan(),
        car(),
        car(operation_id="second", evidence_start=1, evidence="…"),
        fact("fuel_type", "diesel", CAR),
        text="……",
    )
    owner = {"opportunity_id": first.keys["plan"]}
    car1 = {**owner, "vehicle_id": first.keys["car"]}
    car2 = {**owner, "vehicle_id": first.keys["second"]}
    change = revision("correct_fact", first.keys["op3"])
    for mid, invalid in enumerate(
        [
            fact("fuel_type", "electric", car2, **change),
            fact("transmission", "manual", car1, **change),
            fact(
                "fuel_type", "electric", car1, operation="correct_fact", target_operation_id="op3"
            ),
            revision("resolve_event", first.keys["op3"], resolution="completed"),
        ],
        2,
    ):
        before = analysis.state
        result = submit(mid, invalid)
        assert result.issues and not result.operations and analysis.state == before
    correction = submit(6, fact("fuel_type", "electric", car1, **change))
    assert analysis.state.vehicles[first.keys["car"]]["fuel_type"].value == "electric"
    assert submit(7, revision("clear_fact", first.keys["op3"])).issues
    cleared = submit(8, revision("clear_fact", correction.keys["op0"]))
    assert not cleared.issues and not analysis.state.vehicles[first.keys["car"]]
    assert not submit(9, revision("retract", cleared.keys["op0"])).issues
    assert analysis.state.vehicles[first.keys["car"]]["fuel_type"].value == "electric"
    assert not submit(10, revision("retract", correction.keys["op0"])).issues
    assert analysis.state.vehicles[first.keys["car"]]["fuel_type"].value == "diesel"


def test_correct_event_replaces_only_its_target_and_retraction_restores_it(analysis, submit):
    first = submit(1, plan(), event("pricing_request", PLAN), event("financing_blocked", PLAN))
    scope = {"opportunity_id": first.keys["plan"]}
    change = revision("correct_event", first.keys["op1"])
    fixed = submit(2, event("financing_inquiry", scope, **change))
    assert not fixed.issues
    assert [s.kind for s in analysis.state.signals] == ["financing_blocked", "financing_inquiry"]
    assert lead_score(analysis.state) == 17
    assert submit(3, event("negotiation", scope, **change)).issues
    assert submit(4, revision("retract", fixed.keys["op0"]), speaker="salesperson").issues
    assert not submit(5, revision("retract", fixed.keys["op0"])).issues
    assert [s.kind for s in analysis.state.signals] == ["pricing_request", "financing_blocked"]
    assert lead_score(analysis.state) == 15


def test_only_valid_resolutions_close_open_items_and_preserve_sources(analysis, submit):
    first = submit(
        1,
        event("unanswered_question", {"content": "Livraison ?"}, modality="question"),
        event("agreed_appointment", {"appointment_action": "meeting"}),
    )
    answer = revision("resolve_event", first.keys["op0"], resolution="answered")
    assert submit(2, answer).issues
    assert submit(3, {**answer, "resolution": "withdrawn"}, speaker="salesperson").issues
    assert len(analysis.state.events) == 2
    result = submit(4, answer, speaker="salesperson")
    assert not result.issues and "Livraison" not in customer_summary(analysis.state)
    assert analysis.state.history[first.keys["op0"]].source_message_id == "1"
    assert analysis.state.history[result.keys["op0"]].source_message_id == "4"
    assert submit(5, answer, speaker="salesperson").issues
    assert not submit(
        6, revision("resolve_event", first.keys["op1"], resolution="cancelled")
    ).issues
    assert not analysis.state.events


def test_quote_has_a_single_owner_and_terminal_resolution(analysis, submit):
    initial = submit(1, event("quotation_request", {**CAR, **NEW_QUOTE}), car(), plan())
    key = initial.keys["op0"]
    target = {
        "quotation_id": key,
        "opportunity_id": initial.keys["plan"],
        "vehicle_id": initial.keys["car"],
    }
    before = analysis.state
    assert submit(2, event("quotation_withdrawn", target, **revision("correct_event", key))).issues
    assert submit(
        3, revision("resolve_event", key, resolution="fulfilled"), speaker="salesperson"
    ).issues
    assert submit(4, event("quotation_delivered", target)).issues
    assert analysis.state == before
    delivered = submit(5, event("quotation_delivered", target), speaker="salesperson")
    assert not delivered.issues and not analysis.state.drafts
    assert submit(6, event("quotation_withdrawn", target)).issues
    assert submit(7, event("quotation_request", target)).issues
    assert analysis.state.quotations[key].status == "fulfilled"
    assert not submit(8, revision("retract", delivered.keys["op0"]), speaker="salesperson").issues
    assert analysis.state.quotations == before.quotations


def test_transcript_replacement_invalidates_later_targets_and_context_only(analysis, submit):
    voice = {"source_part": "voice_transcript"}
    old = submit(1, plan(), fact("city", "Fès"), text="Fès", **voice)
    background = [{"source_message_id": "1", **voice, "revision": 1}]
    later = submit(
        2,
        event("pricing_request", {"opportunity_id": old.keys["plan"]}),
        event("call_requested", context_sources=background),
        fact("city", "Rabat", **revision("correct_fact", old.keys["op1"])),
        fact("preferred_language", "ar"),
        text="Rabat",
    )
    assert (
        not later.issues and analysis.state.calls_allowed and analysis.state.city.value == "Rabat"
    )
    assert lead_score(analysis.state) == 15
    replacement = submit(1, revision("retract", later.keys["op3"]), revision=2, **voice)
    assert replacement.issues and not replacement.operations
    assert not analysis.state.city and not analysis.state.opportunities
    assert analysis.state.calls_allowed is None and not lead_score(analysis.state)
    assert analysis.state.profile["preferred_language"].value == "ar"
    assert set(analysis.state.history) == {later.keys["op3"]}


def test_cross_conversation_ids_are_not_authority(analysis, submit, customer, output):
    first = submit(1, plan(), event("pricing_request", PLAN))
    message = customer("…")
    raw = output(message, plan(), event("pricing_request", PLAN))
    assert ConversationAnalysis("thread").submit(message, raw).keys == first.keys
    other = ConversationAnalysis("other")
    assert other.submit(message, raw).keys != first.keys
    before = other.state
    next_message = customer("…", "2")
    result = other.submit(
        next_message,
        output(
            next_message,
            event("ready_to_purchase", {"opportunity_id": first.keys["plan"]}),
            revision("retract", first.keys["op1"]),
        ),
    )
    assert len(result.issues) == 2 and not result.operations
    assert other.state == before and lead_score(analysis.state) == 15


def test_independent_plans_do_not_share_vehicles_scores_or_lost_interest(analysis, submit):
    first = submit(
        1,
        plan(),
        car(),
        fact("model", "Clio", CAR),
        event("quotation_request", {**CAR, **NEW_QUOTE}),
        text="Clio",
    )
    second = submit(
        2,
        plan(),
        car(),
        fact("model", "Clio", CAR),
        event("within_7_days", PLAN),
        fact("is_competitor", True, CAR),
        text="Clio",
    )
    owner, other = first.keys["plan"], second.keys["plan"]
    assert len(analysis.state.vehicles) == len(analysis.state.opportunities) == 2
    assert lead_score(analysis.state, owner) == 28
    assert lead_score(analysis.state, other) == 25
    assert lead_score(analysis.state) == 28
    wrong = {"opportunity_id": other, "vehicle_id": first.keys["car"]}
    assert submit(3, fact("fuel_type", "diesel", wrong)).issues
    submit(4, event("no_longer_interested", {"opportunity_id": owner}))
    assert not analysis.state.drafts and lead_score(analysis.state, owner) == 0
    assert lead_score(analysis.state) == 25
    submit(5, event("general_inquiry", {"opportunity_id": owner}))
    assert lead_score(analysis.state, owner) == 0


@pytest.mark.parametrize("reverse", [True, False])
def test_contradictions_have_no_order_dependent_winner_and_denial_wins(analysis, submit, reverse):
    items = [
        plan(),
        event("call_requested"),
        event("contact_directive", {"action": "all", "allowed": False}),
        event("financing_blocked", PLAN),
        event("financing_approved", PLAN),
        event("within_7_days", PLAN),
        event("over_90_days", PLAN),
        fact("budget_min", 130000, {**PLAN, **mad(1)}),
        fact("budget_max", 120000, {**PLAN, **mad(1)}),
    ]
    result = submit(1, *(items[::-1] if reverse else items))
    assert result.issues and [item.kind for item in result.operations] == ["contact_directive"]
    assert not analysis.state.opportunities and analysis.state.calls_allowed is False
    assert not analysis.state.drafts
    submit(2, event("contact_directive", {"action": "call", "allowed": True}))
    assert analysis.state.calls_allowed and not analysis.state.drafts
    submit(3, event("call_requested"))
    assert analysis.state.drafts == {"call"} and analysis.state.permission("email") is False


def test_mutating_returned_lists_cannot_change_accepted_evidence(analysis, submit):
    result = submit(1, plan(), car(), fact("desired_options", ["GPS"], CAR))
    result.operations[-1].value.append("changed")
    analysis.state.vehicles[result.keys["car"]]["desired_options"].value.clear()
    assert analysis.state.vehicles[result.keys["car"]]["desired_options"].value == ["GPS"]
