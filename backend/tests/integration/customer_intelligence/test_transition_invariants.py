"""Cross-operation invariants verified from fresh PostgreSQL sessions."""

from datetime import UTC, datetime, timedelta
from itertools import permutations
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.conversations.models import Message as InboxMessage
from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.persistence import restore_fiche_snapshot
from app.customer_intelligence.queries import load_entries, load_fiche_entries
from app.customer_intelligence.schemas import Message
from tests.unit.customer_intelligence.wire import (
    CAR,
    NEW_QUOTE,
    PLAN,
    car,
    encode,
    event,
    fact,
    mad,
    plan,
)


def change(operation, target, **fields):
    return {"operation": operation, "target_operation_id": target, **fields}


def stage(box, second, *, seller=False, status=None, handle=None, voice=False, revision=1):
    message = Message(
        source_message_id=handle or str(second),
        source_part="voice_transcript" if voice else "text",
        speaker="salesperson" if seller else "customer",
        revision=revision,
        text=f"Rabat Meknès Tanger / {second} / {revision}",
    )
    mid = box.stage(message)
    with box.sessions.begin() as db:
        row = db.get(InboxMessage, mid)
        row.message_timestamp = datetime(2026, 2, 1, tzinfo=UTC) + timedelta(seconds=second)
        if status:
            row.status = status
    return mid, message


def submit(box, second, *operations, **options):
    mid, message = stage(box, second, **options)
    result = box.reopen().submit(message, encode(message, *operations), message_id=mid)
    assert box.reopen().history()[-1] == result
    return result


@pytest.mark.parametrize("order", list(permutations(range(3))))
@pytest.mark.parametrize("vehicle", [False, True])
def test_mixed_endpoints_and_unrelated_signal(analysis, vehicle, order):
    old, new = ("budget_min", "budget_max") if vehicle else ("budget_max", "budget_min")
    first = submit(
        analysis, 1, plan(), car(), fact(old, 150000, {**(CAR if vehicle else PLAN), **mad(1)})
    )
    scope = {"opportunity_id": first.keys["plan"]}
    if vehicle:
        scope["vehicle_id"] = first.keys["car"]
    values = (
        {"budget_min": 80000, "budget_max": 100000}
        if vehicle
        else {"budget_min": 168300, "budget_max": 189700}
    )
    items = [
        fact(new, values[new], {**scope, **mad(2)}, operation_id="new"),
        fact(
            old,
            values[old],
            {**scope, **mad(2)},
            operation_id="correct",
            **change("correct_fact", first.keys["op2"]),
        ),
        event("pricing_request", scope, operation_id="price"),
    ]
    result = submit(analysis, 2, *(items[i] for i in order))
    state = analysis.reopen().state
    assert not result.issues and len(result.operations) == 3
    fields = (
        state.vehicles[first.keys["car"]] if vehicle else state.opportunities[first.keys["plan"]]
    )
    assert {name: item.value for name, item in fields.items()} == values
    assert state.signals[0].key == result.keys["price"]


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_clear_replace_and_correct_other_bound(analysis, order):
    first = submit(
        analysis,
        1,
        plan(),
        fact("budget_min", 125000, {**PLAN, **mad(1)}),
        fact("budget_max", 165000, {**PLAN, **mad(1)}),
    )
    scope = {"opportunity_id": first.keys["plan"], **mad(2)}
    operations = [
        change("clear_fact", first.keys["op2"]),
        fact("budget_max", 280000, scope),
        fact("budget_min", 240000, scope, **change("correct_fact", first.keys["op1"])),
    ]
    result = submit(analysis, 2, *(operations[i] for i in order))
    state = analysis.reopen().state
    assert not result.issues and not state.conflicts
    assert {k: v.value for k, v in state.opportunities[first.keys["plan"]].items()} == {
        "budget_min": 240000,
        "budget_max": 280000,
    }


@pytest.mark.parametrize("reverse", [True, False])
def test_set_does_not_override_existing_bound_to_permit_invalid_range(analysis, reverse):
    first = submit(analysis, 1, plan(), fact("budget_max", 110000, {**PLAN, **mad(1)}))
    scope = {"opportunity_id": first.keys["plan"], **mad(2)}
    items = [fact("budget_min", 130000, scope), fact("budget_max", 150000, scope)]
    result = submit(analysis, 2, *(items[::-1] if reverse else items))
    assert result.issues
    fields = analysis.reopen().state.opportunities[first.keys["plan"]]
    assert {name: item.value for name, item in fields.items()} == {"budget_max": 110000}


@pytest.mark.parametrize("reverse", [True, False])
def test_nested_retractions_in_one_receipt_validate_against_same_snapshot(analysis, reverse):
    first = submit(analysis, 1, fact("city", "Rabat"))
    edit = submit(analysis, 2, fact("city", "Tanger", **change("correct_fact", first.keys["op0"])))
    items = [change("retract", first.keys["op0"]), change("retract", edit.keys["op0"])]
    review = submit(analysis, 3, *(items[::-1] if reverse else items))
    assert review.issues and len(review.operations) == 1
    assert analysis.reopen().state.city.value == "Rabat"


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_signals_drafts_and_loss_follow_actual_time(analysis, order):
    original = submit(analysis, 1, plan())
    scope = {"opportunity_id": original.keys["plan"]}
    turns = [
        (
            10,
            [
                event("financing_approved", scope),
                event("within_7_days", scope),
                event("test_drive_request", scope),
            ],
        ),
        (20, [event("no_longer_interested", scope)]),
        (
            30,
            [
                event("financing_blocked", scope),
                event("over_90_days", scope),
                event("pricing_request", scope),
            ],
        ),
    ]
    for index in order:
        second, ops = turns[index]
        assert not submit(analysis, second, *ops).issues
    state = analysis.reopen().state
    assert not state.drafts and lead_score(state) == 20
    assert {s.kind for s in state.active_signals} == {
        "no_longer_interested",
        "financing_blocked",
        "over_90_days",
        "pricing_request",
    }
    assert "Customer reports financing declined" in customer_summary(state)
    assert [r.message.source_message_id for r in analysis.reopen().history()] == [
        "1",
        *(str(turns[i][0]) for i in order),
    ]


def test_backdated_operations_cannot_reference_future_entities_history_or_context(analysis):
    first = submit(
        analysis,
        50,
        plan(),
        car(),
        fact("city", "Rabat"),
        event("quotation_request", {**CAR, **NEW_QUOTE}),
        event("agreed_appointment", {"appointment_action": "meeting"}),
    )
    p = {"opportunity_id": first.keys["plan"]}
    v = {**p, "vehicle_id": first.keys["car"]}
    q = {**v, "quotation_id": first.keys["op3"]}
    baseline = analysis.reopen().state
    older = submit(
        analysis,
        15,
        car(p),
        fact("transmission", "manual", v),
        fact("city", "Tanger", **change("correct_fact", first.keys["op2"])),
        event("quotation_withdrawn", q),
        change("resolve_event", first.keys["op4"], resolution="cancelled"),
        event(
            "call_requested",
            context_sources=[{"source_message_id": "50", "source_part": "text", "revision": 1}],
        ),
    )
    assert older.issues and not older.operations and analysis.reopen().state == baseline
    early = submit(analysis, 25, event("quotation_delivered", q), seller=True, status="delivered")
    assert early.issues and not early.operations and analysis.reopen().state == baseline
    for second, op in [(35, "clear_fact"), (45, "retract")]:
        result = submit(analysis, second, change(op, first.keys["op2"]))
        assert result.issues and not result.operations
    assert analysis.reopen().state == baseline


def test_nested_consent_and_fact_changes_do_not_reach_forward_in_time(analysis):
    submit(analysis, 10, event("call_refused"), fact("city", "Rabat"))
    request = submit(analysis, 20, event("call_requested"), fact("profession", "Architecte"))
    undo = submit(analysis, 40, *[change("retract", k) for k in request.keys.values()])
    assert analysis.reopen().state.calls_allowed is False
    early = submit(analysis, 30, *[change("retract", k) for k in undo.keys.values()])
    assert early.issues and not early.operations
    state = analysis.reopen().state
    assert state.calls_allowed is False and not state.drafts and "profession" not in state.profile
    later = submit(analysis, 60, *[change("retract", k) for k in undo.keys.values()])
    assert not later.issues and analysis.reopen().state.calls_allowed is True
    assert analysis.reopen().state.profile["profession"].value == "Architecte"
    blocked = submit(analysis, 55, change("retract", later.keys["op0"]))
    assert blocked.issues and not blocked.operations and analysis.reopen().state.calls_allowed


@pytest.mark.parametrize("operation", ["correct_fact", "clear_fact", "retract"])
def test_delayed_competing_edit_of_a_superseded_value_cannot_erase_a_newer_chain(
    analysis, operation
):
    first = submit(analysis, 10, fact("city", "Rabat"))
    target = first.keys["op0"]
    edit = submit(analysis, 30, fact("city", "Tanger", **change("correct_fact", target)))
    newest = submit(
        analysis, 40, fact("city", "Meknès", **change("correct_fact", edit.keys["op0"]))
    )
    late = change(operation, target)
    if operation == "correct_fact":
        late = fact("city", "Rabat", **late)
    result = submit(analysis, 20, late, event("call_refused"))
    assert result.issues and set(result.keys) == {"op1"}
    state = analysis.reopen().state
    assert state.city.key == newest.keys["op0"] and state.calls_allowed is False
    assert analysis.reopen().history() == [first, edit, newest, result]


@pytest.mark.parametrize("reverse", [False, True])
def test_ambiguous_endpoint_cannot_leave_an_order_dependent_partial_range(analysis, reverse):
    changes = [
        fact("budget_min", 65000, {**PLAN, **mad(1)}),
        fact("budget_min", 85000, {**PLAN, **mad(1)}),
        fact("budget_max", 70000, {**PLAN, **mad(1)}),
    ]
    result = submit(
        analysis, 1, plan(), *(changes[::-1] if reverse else changes), event("call_refused")
    )
    assert result.issues and len(result.operations) == 1
    state = analysis.reopen().state
    assert not state.opportunities and state.calls_allowed is False


@pytest.mark.parametrize("reverse", [False, True])
def test_equivalent_atoms_do_not_choose_different_background_links_by_position(analysis, reverse):
    submit(analysis, 10, voice=True)
    background = [{"source_message_id": "10", "source_part": "voice_transcript", "revision": 1}]
    items = [
        event("call_refused", operation_id="direct"),
        event("call_refused", operation_id="dependent", context_sources=background),
    ]
    receipt = submit(analysis, 20, *(items[::-1] if reverse else items))
    assert receipt.issues and set(receipt.keys) == {"direct"}
    submit(analysis, 10, voice=True, revision=2)
    assert analysis.reopen().state.calls_allowed is False


def test_delayed_voice_at_original_position_revalidates_following_corrections_and_manual_lock(
    analysis,
):
    first = submit(analysis, 10, fact("city", "Rabat"))
    later = submit(
        analysis, 50, fact("city", "Tanger", **change("correct_fact", first.keys["op0"]))
    )
    submit(analysis, 60, fact("city", "Meknès", **change("correct_fact", later.keys["op0"])))
    middle = submit(analysis, 30, event("call_requested"), voice=True)
    assert not middle.issues and analysis.reopen().state.city.value == "Meknès"
    submit(analysis, 40, event("call_refused"))
    submit(analysis, 30, event("call_requested"), voice=True, revision=2)
    state = analysis.reopen().state
    assert state.calls_allowed is False and state.city.value == "Meknès"
    analysis.reopen().set_manual_city("Agadir", request_id=uuid4())
    submit(analysis, 5, fact("preferred_language", "ar"))
    assert analysis.reopen().state.city.value == "Agadir"


@pytest.mark.parametrize("replace_voice", [False, True])
def test_queue_replay_matches_fiche_after_delivery_failure_and_empty_transcript_revision(
    analysis, replace_voice,
):
    submit(analysis, 10, voice=True)
    context = [{"source_message_id": "10", "source_part": "voice_transcript", "revision": 1}]
    request = submit(
        analysis, 20, plan(), car(), fact("model", "Rabat", CAR),
        event("call_requested", context_sources=context),
        event("quotation_request", {**CAR, **NEW_QUOTE}, context_sources=context),
    )
    scope = {"opportunity_id": request.keys["plan"], "vehicle_id": request.keys["car"]}
    submit(analysis, 25, fact("model", "Tanger", scope, **change("correct_fact", request.keys["op2"])))
    submit(
        analysis, 30, event("quotation_delivered", {**scope, "quotation_id": request.keys["op4"]}),
        seller=True,
    )
    stage(analysis, 30, seller=True, status="failed")
    if replace_voice:
        submit(analysis, 10, voice=True, revision=2)

    thread = analysis.conversation_id
    with analysis.sessions() as db:
        reference = restore_fiche_snapshot(
            thread, load_entries(db, user_id=analysis.user_id, conversation_id=thread),
        )
        optimized = restore_fiche_snapshot(
            thread, load_fiche_entries(db, user_id=analysis.user_id, conversation_ids=[thread]),
            reuse_verified_bindings=True,
        )

    assert optimized == reference
    assert optimized.state.vehicles[scope["vehicle_id"]]["model"].value == "Tanger"
    quote = optimized.state.quotations.get(request.keys["op4"])
    if replace_voice:
        assert quote is None and optimized.state.calls_allowed is None
    else:
        assert quote is not None and quote.status == "open"
        assert optimized.state.calls_allowed is True


@pytest.mark.parametrize("status", ["pending", "failed"])
@pytest.mark.parametrize(
    "kind,details,outcome",
    [
        ("unanswered_question", {"content": "Garantie ?"}, "answered"),
        ("missing_information", {"content": "Tarif"}, "fulfilled"),
        ("agreed_appointment", {"appointment_action": "meeting"}, "completed"),
        ("action_requested", {"action": "email", "content": "Brochure"}, "fulfilled"),
    ],
)
def test_verified_send_required_for_every_outbound_resolution(
    analysis, status, kind, details, outcome
):
    request = submit(analysis, 1, event(kind, details))
    target = request.keys["op0"]
    answer = change("resolve_event", target, resolution=outcome)
    with pytest.raises(ValueError):
        submit(analysis, 2, answer, seller=True, status=status)
    assert analysis.reopen().history() == [request] and target in analysis.reopen().state.events
    sent = submit(analysis, 2, answer, seller=True, status="sent")
    assert not sent.issues and target not in analysis.reopen().state.events
    stage(analysis, 2, seller=True, status="failed")
    assert target in analysis.reopen().state.events and analysis.reopen().history() == [
        request,
        sent,
    ]
    retry = submit(analysis, 3, answer, seller=True, status="read")
    assert not retry.issues and target not in analysis.reopen().state.events
    stage(analysis, 2, seller=True, status="delivered")
    assert analysis.reopen().history() == [request, sent, retry]
    assert target not in analysis.reopen().state.events
    with analysis.sessions() as db:
        receipts = db.scalars(
            select(IntelligenceEntry)
            .filter_by(conversation_id=analysis.conversation_id)
            .order_by(IntelligenceEntry.position)
        ).all()
        assert len(receipts) == 3 and receipts[2].failed_delivery_ids == [receipts[1].message_id]


def test_failed_outbound_retraction_and_background_source_cannot_affect_projection(analysis):
    q = submit(analysis, 10, event("unanswered_question", {"content": "Stock ?"}))
    answer = submit(
        analysis, 20, change("resolve_event", q.keys["op0"], resolution="answered"), seller=True
    )
    undo = change("retract", answer.keys["op0"])
    with pytest.raises(ValueError):
        submit(analysis, 30, undo, seller=True, status="failed")
    assert not analysis.reopen().state.events
    restored = submit(analysis, 30, undo, seller=True, status="sent")
    assert not restored.issues and q.keys["op0"] in analysis.reopen().state.events
    context = [{"source_message_id": "30", "source_part": "text", "revision": 1}]
    linked = submit(analysis, 40, event("call_requested", context_sources=context))
    assert not linked.issues and analysis.reopen().state.calls_allowed
    stage(analysis, 30, seller=True, status="failed")
    state = analysis.reopen().state
    assert not state.events and not state.drafts and state.calls_allowed is None
    assert analysis.reopen().history() == [q, answer, restored, linked]
