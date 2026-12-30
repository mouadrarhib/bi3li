"""Grade fixture evidence against accepted transitions without touching admission."""

import json

import pytest

from app.customer_intelligence.service import ConversationAnalysis
from evaluation.equivalence import consent_equivalent, reviewed_checks
from evaluation.thinking import CASES, REVIEW, check
from tests.unit.customer_intelligence.wire import PLAN, car, encode, event, fact, plan


def fixture(name, number):
    case = next(c for c in json.loads(CASES.read_text()) if c["name"] == name)
    return case["turns"][number - 1], json.loads(REVIEW.read_text())[f"{name}/{number}"]["labels"]


@pytest.mark.parametrize(
    ("change", "allowed"),
    [
        ("correction", True),
        ("retract_refuse", True),
        ("split_evidence", False),
        ("unrelated_undo", False),
        ("no_target", False),
        ("wrong_channel", False),
        ("global", False),
        ("permission", False),
        ("partial_quote", False),
        ("extra", False),
    ],
)
def test_only_equivalent_refusal_with_exact_target_and_preserved_channels(
    customer, change, allowed
):
    a = ConversationAnalysis()
    msg = customer("Appelez-moi, mais pas de messages.")
    first = a.submit(
        msg,
        encode(
            msg,
            event("call_requested"),
            event("contact_directive", {"action": "message", "allowed": False}),
        ),
    )
    before = a.state
    turn, labels = fixture("channel", 2)
    msg = customer(turn["text"], "2")
    target = first.keys["op0"]
    action = {"wrong_channel": "message", "global": "all"}.get(change, "call")
    refusal = event(
        "contact_directive",
        {"action": action, "allowed": change == "permission"},
        evidence="je voulais dire" if change == "partial_quote" else "ne m'appelez pas",
    )
    if change == "retract_refuse":
        ops = [{"operation": "retract", "target_operation_id": target}, refusal]
    elif change in {"split_evidence", "unrelated_undo"}:
        quote = "J'ai fait une erreur" if change == "split_evidence" else "je voulais dire"
        ops = [{"operation": "retract", "target_operation_id": target, "evidence": quote}, refusal]
    elif change in {"wrong_channel", "global", "no_target"}:
        ops = [refusal]
    else:
        ops = [refusal | {"operation": "correct_event", "target_operation_id": target}]
    if change == "extra":
        ops.append(plan())
    receipt = a.submit(msg, encode(msg, *ops))
    strict = check(turn["expected"], before, receipt, a.state)
    result = reviewed_checks(strict, labels, before, receipt, a.state)
    assert not strict["events"]
    assert all(result.values()) is allowed
    assert consent_equivalent(before, receipt, a.state, labels["refusal_span"], [0, 20]) is (
        allowed or change == "split_evidence"
    )


@pytest.mark.parametrize(
    ("value", "quote", "allowed"),
    [
        ("لشي خدمة ديال التوصيل", "لشي خدمة ديال التوصيل", True),
        ("لشي خدمة ديال التوصيل", "التوصيل", False),
        ("إكسبريس لشي خدمة ديال التوصيل", "إكسبريس لشي خدمة ديال التوصيل", False),
        ("التوصيل", "إكسبريس", False),
        ("خدمة", "لشي خدمة ديال التوصيل", False),
    ],
)
def test_only_labelled_complete_source_spans_get_credit(customer, value, quote, allowed):
    a = ConversationAnalysis()
    turn, labels = fixture("delivery", 1)
    before = a.state
    msg = customer(turn["text"])
    receipt = a.submit(
        msg, encode(msg, plan(), car(), fact("intended_usage", value, PLAN, evidence=quote))
    )
    strict = check(turn["expected"], before, receipt, a.state)
    reviewed = reviewed_checks(strict, labels, before, receipt, a.state)
    assert reviewed["intended_usage"] is allowed
    assert not reviewed["models"]  # Valid use cannot supply the missing vehicle model.
