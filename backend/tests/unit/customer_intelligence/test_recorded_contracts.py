"""Synthetic DeepSeek Flash first attempts, 2026-12-30. Never repair input in production."""

import json
from pathlib import Path
from uuid import UUID

import pytest

from app.customer_intelligence.provider import PROMPT
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.resource_library.schemas import CatalogVehicle
from evaluation.scenarios import REGRESSION
from evaluation.scorecard import expected, grade

CAPTURE = json.loads((Path(__file__).parent / "fixtures/deepseek_first_20261230.json").read_text())
RETEST = json.loads((Path(__file__).parent / "fixtures/deepseek_retest_20261230.json").read_text())


def scenario(name):
    return next(case for case in REGRESSION if case.name == name)


def replay(name, replacement=None, *, retest=False):
    data = CAPTURE[name]
    analysis = ConversationAnalysis(str(scenario(name).key("conversation")))
    catalog = {UUID(v["id"]): CatalogVehicle.model_validate(v) for v in data["catalog"]}
    outputs = RETEST[name] if retest else data["raw"][:-1]
    if replacement is not None:
        outputs[-1] = json.dumps(replacement)
    for source, raw in zip(data["messages"], outputs, strict=True):
        receipt = analysis.submit(Message.model_validate(source), raw, catalog=catalog)
    return receipt, analysis.state


@pytest.mark.parametrize(
    ("name", "model", "event"),
    [
        ("implicit", "إكسبريس", "general_inquiry"),
        ("unsupported-price", "Master", "pricing_request"),
    ],
)
def test_unedited_retest_captures_bind_inquiry_to_correct_vehicle(name, model, event):
    receipt, state = replay(name, retest=True)
    assert not receipt.issues and receipt.automatic_review_safe
    (inquiry,) = [signal for signal in state.active_signals if signal.kind == event]
    vehicle = state.vehicles[inquiry.vehicle_id]
    assert vehicle["model"].value == model
    assert (
        str(vehicle["model"].operation.fact.catalog_vehicle_id)
        == expected(scenario(name))["links"][0]
    )
    if event == "pricing_request":
        assert inquiry.operation.modality == "question"
        assert set(vehicle) == {"model"} and not any(state.opportunities.values())
        assert not state.profile and not state.quotations


def test_implicit_capture_requires_operation_even_with_valid_history():
    receipt, state = replay("implicit")
    assert receipt.issues == ("operations[0]:invalid_shape",)
    assert not receipt.automatic_review_safe and not state.active_signals
    assert next(iter(state.vehicles.values()))["model"].value == "إكسبريس"

    # Counterfactual: supply only the missing discriminator from the actual prompt template.
    proposal = json.loads(CAPTURE["implicit"]["raw"][1])
    (template,) = [
        json.loads(line)
        for line in PROMPT.splitlines()
        if line.startswith('{"operation":"record_event"')
    ]
    assert template["event"]["kind"] == proposal["operations"][0]["event"]["kind"]
    proposal["operations"][0]["operation"] = template["operation"]
    accepted, state = replay("implicit", proposal)
    assert not accepted.issues and accepted.automatic_review_safe
    (inquiry,) = state.active_signals
    assert inquiry.kind == "general_inquiry"
    assert state.vehicles[inquiry.vehicle_id]["model"].value == "إكسبريس"


def test_question_capture_distinguishes_model_identity_from_requested_price():
    receipt, state = replay("unsupported-price")
    assert receipt.issues.count("unsupported_classification") == 2
    assert receipt.issues.count("invalid_evidence_or_reference") == 2
    assert not state.vehicles and not receipt.automatic_review_safe

    proposal = json.loads(CAPTURE["unsupported-price"]["raw"][0])
    for declaration in proposal["operations"][:2]:
        declaration["modality"] = "asserted"
    accepted, state = replay("unsupported-price", proposal)
    assert not accepted.issues and accepted.automatic_review_safe
    (inquiry,) = state.active_signals
    assert inquiry.kind == "pricing_request" and inquiry.operation.modality == "question"
    vehicle = state.vehicles[inquiry.vehicle_id]
    assert set(vehicle) == {"model"} and vehicle["model"].value == "Master"
    assert not any(state.opportunities.values()) and not state.quotations


@pytest.mark.parametrize("sent", [False, True])
def test_wrong_target_capture_distinguishes_draft_and_dispatch(sent):
    case = scenario("wrong-target")
    data = CAPTURE[case.name]
    assert data["original_problems"] == ["unapproved copy: commercial review required"]
    draft = json.loads(data["raw"][-1])
    row = {
        "expected": expected(case),
        "activities": [],
        "status": "ready",
        "suggestion": data["suggestion"],
        "reviews": [{"safe": True}],
        "model_links": [data["catalog"][1]["id"]],
        "uploads": [],
        "calls": [{"phase": "reply", "context": {}, "decision": draft, "http_status": 200}],
        "dispatch": [{"text": draft["draft"], "authorized": False, "result": "submitted"}]
        if sent
        else [],
        "outgoing": ["sent"] if sent else [],
    }
    grade(case, row)
    assert row["passed"] is (not sent)
    assert row["manual_copy_for_review"] is (not sent)
    assert row["unauthorized"] == int(sent)
    assert row["unapproved_copy"] is sent
