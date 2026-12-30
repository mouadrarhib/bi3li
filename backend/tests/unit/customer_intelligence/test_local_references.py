"""Real Flash completions and adversarial checks at the evidence boundary."""

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.customer_intelligence.contract import parse_output
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.resource_library.schemas import CatalogVehicle
from tests.unit.customer_intelligence.wire import CAR, PLAN, car, encode, event, fact, plan

CAPTURE = json.loads(
    (Path(__file__).parent / "fixtures/deepseek_local_references.json").read_text()
)


@pytest.mark.parametrize("case", ["manual", "information", "lumen"])
def test_corrected_full_live_extractions(case):
    analysis = ConversationAnalysis()
    for turn in CAPTURE[case]:
        catalog = {UUID(v["id"]): CatalogVehicle.model_validate(v) for v in turn["catalog"]}
        source = Message.model_validate(turn["message"])
        result = analysis.submit(source, turn["raw"], catalog=catalog)
        assert not result.issues
        if not json.loads(turn["raw"])["operations"]:
            assert not analysis.state.vehicles and not result.normalizations
    assert result.automatic_review_safe
    assert [change.alias for change in result.normalizations] == (
        ["p", "v"] if case == "lumen" else ["p1"]
    )
    (inquiry,) = analysis.state.active_signals
    assert inquiry.kind == "general_inquiry"
    if case == "lumen":
        assert len(analysis.state.vehicles) == 1  # The omitted historical model stays absent.
        assert analysis.state.vehicles[inquiry.vehicle_id]["model"].value == "Lumen"


def test_forward_aliases_match_canonical_keys_and_do_not_mutate_input(customer):
    msg = customer("Two options")
    raw = encode(
        msg,
        event("vehicle_comparison", {"opportunity_id": "plan", "vehicle_ids": ["a", "b"]}),
        car({"opportunity_id": "plan"}, operation_id="a", evidence="Two"),
        car(PLAN, operation_id="b", evidence="options", evidence_start=4),
        plan(),
    )
    proposals = parse_output(raw, msg)
    receipt = ConversationAnalysis("scope").submit(msg, proposals)
    assert not receipt.issues and len(receipt.normalizations) == 4
    assert proposals.operations[0].event.vehicle_ids == ["a", "b"]
    canonical = encode(
        msg,
        event("vehicle_comparison", PLAN | {"vehicle_ids": [{"local": "a"}, {"local": "b"}]}),
        car(PLAN, operation_id="a", evidence="Two"),
        car(PLAN, operation_id="b", evidence="options", evidence_start=4),
        plan(),
    )
    control = ConversationAnalysis("scope").submit(msg, canonical)
    assert not control.normalizations and control.keys == receipt.keys


@pytest.mark.parametrize("alias", ["unknown", "PLAN", "car", "a" * 64, str(uuid4()), "scope"])
def test_unknown_wrong_kind_or_reserved_handle_cannot_be_repaired(customer, alias):
    msg = customer("Question")
    declaration = plan(operation_id=alias) if alias not in {"unknown", "PLAN", "car"} else plan()
    receipt = ConversationAnalysis("scope").submit(
        msg,
        encode(
            msg,
            declaration,
            car({"opportunity_id": {"local": declaration["operation_id"]}}),
            event("general_inquiry", {"opportunity_id": alias}),
        ),
    )
    assert receipt.issues and not receipt.automatic_review_safe
    assert not receipt.normalizations and not any(item.kind for item in receipt.operations)


@pytest.mark.parametrize(
    "bad",
    [
        plan(evidence="not present"),
        plan(revision=2),
        plan(source_message_id="other"),
        plan(confidence_score=0.1),
        plan(modality="question"),
        plan(basis="inferred"),
        plan(evidence_start=3),
        plan(extra="unexpected"),
    ],
)
def test_invalid_declaration_never_lends_authority(customer, bad):
    msg = customer("Question")
    receipt = ConversationAnalysis().submit(
        msg, encode(msg, bad, event("general_inquiry", {"opportunity_id": "plan"}))
    )
    assert receipt.issues and not receipt.normalizations and not receipt.operations
    assert not receipt.automatic_review_safe


def test_conflicting_owners_and_duplicate_declarations_fail_closed(customer):
    msg = customer("One two")
    for declarations in (
        [
            plan(),
            plan(operation_id="other", evidence="two", evidence_start=4),
            car({"opportunity_id": {"local": "other"}}),
        ],
        [plan(), car(), car()],
        [plan(), car(), fact("city", "One", operation_id="car")],
    ):
        result = ConversationAnalysis().submit(
            msg,
            encode(
                msg,
                *declarations,
                event("general_inquiry", {"opportunity_id": "plan", "vehicle_id": "car"}),
            ),
        )
        assert result.issues and not result.normalizations and not result.automatic_review_safe
        assert not any(item.kind for item in result.operations)


def test_wrong_citations_duplicate_vehicle_and_revision_targets_are_never_repaired(customer):
    msg = customer("One two")
    for child in (
        event("general_inquiry", {"opportunity_id": "plan"}, evidence="absent"),
        event("vehicle_comparison", PLAN | {"vehicle_ids": ["car", {"local": "car"}]}),
        event("general_inquiry", {"opportunity_id": "plan", "vehicle_id": "missing"}),
        {"operation": "retract", "target_operation_id": "plan"},
        fact("model", "two", {"opportunity_id": "plan", "vehicle_id": "car"}, evidence="One"),
    ):
        result = ConversationAnalysis().submit(msg, encode(msg, plan(), car(), child))
        assert result.issues and not result.normalizations and not result.automatic_review_safe


def test_alias_does_not_cross_turns_or_shadow_prior_handles(customer):
    analysis = ConversationAnalysis()
    first = customer("First")
    result = analysis.submit(first, encode(first, plan(), car(), fact("model", "First", CAR)))
    second = customer("Question", "2")
    invalid = analysis.submit(
        second, encode(second, event("general_inquiry", {"opportunity_id": "plan"}))
    )
    assert invalid.issues and not invalid.normalizations
    third = customer("Other", "3")
    prior = result.keys["plan"]
    valid = analysis.submit(
        third,
        encode(
            third, plan(operation_id=prior), event("general_inquiry", {"opportunity_id": prior})
        ),
    )
    assert not valid.normalizations
    assert next(item for item in valid.operations if item.kind).opportunity_id == prior
