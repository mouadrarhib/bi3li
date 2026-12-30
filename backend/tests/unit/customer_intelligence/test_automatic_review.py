import pytest

from app.customer_intelligence.service import ConversationAnalysis
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, plan


def test_polite_audio_request_rejects_crm_modality_without_blocking_automatic_review(
    customer, output
):
    message = customer(
        "Pouvez-vous m'envoyer uniquement le vocal de présentation du Dacia Duster ?"
    )
    result = ConversationAnalysis().submit(
        message,
        output(
            message,
            plan(),
            car(),
            fact("model", "Duster", CAR),
            event(
                "action_requested",
                CAR | {"action": "message", "content": "Vocal Duster"},
                modality="question",
            ),
        ),
    )
    assert result.issues == ("unsupported_classification",)
    assert result.automatic_review_safe


def test_arabic_audio_transcript_needs_no_latin_brand_facts(customer, output):
    message = customer(
        "عافاك صيفط ليا التسجيل الصوتي ديال تقديم رونو كليو.", source_part="voice_transcript"
    )
    result = ConversationAnalysis().submit(
        message,
        output(
            message,
            plan(),
            car(),
            fact("brand", "Renault", CAR, evidence="رونو"),
            fact("model", "Clio", CAR, evidence="كليو"),
            event("action_requested", CAR | {"action": "message", "content": "Clio audio"}),
        ),
    )
    assert result.issues == ("unsupported_classification",) * 2
    assert result.automatic_review_safe
    assert {"brand", "model"}.isdisjoint({item.field for item in result.operations})


def test_arabizi_dimensions_request_does_not_need_crm_entities_for_approved_text(customer, output):
    message = customer("Ch7al tol dyal Dacia Duster w ch7al fiha mn blasa?")
    question = {"modality": "question"}
    result = ConversationAnalysis().submit(
        message,
        output(
            message,
            plan(**question),
            car(**question),
            fact("brand", "Dacia", CAR, **question),
            fact("model", "Duster", CAR, **question),
            event("general_inquiry", CAR, **question),
            event("unanswered_question", CAR | {"content": "Dimensions and seats?"}, **question),
        ),
    )
    assert not result.operations
    assert result.issues.count("unsupported_classification") == 4
    assert result.issues.count("invalid_evidence_or_reference") == 2
    assert result.automatic_review_safe


def test_voice_vehicle_correction_does_not_need_inferred_crm_cancellation(customer, output):
    analysis = ConversationAnalysis()
    first = customer("بغيت صورة ديال داسيا داستر.")
    prior = analysis.submit(
        first,
        output(
            first,
            plan(),
            car(),
            fact("brand", "Dacia", CAR, evidence="داسيا"),
            fact("model", "Duster", CAR, evidence="داستر"),
            event("action_requested", CAR | {"action": "message", "content": "Duster photo"}),
        ),
    )
    assert prior.issues == ("unsupported_classification",) * 2
    assert prior.automatic_review_safe
    correction = customer(
        "سمح ليا بدلت الرأي، صيفط ليا غير صورة رونو كليو من الجنب.",
        "2",
        source_part="voice_transcript",
    )
    parent = {"opportunity_id": prior.keys["plan"]}
    scope = parent | {"vehicle_id": {"local": "car"}}
    result = analysis.submit(
        correction,
        output(
            correction,
            car(parent),
            fact("brand", "Renault", scope, evidence="رونو"),
            fact("model", "Clio", scope, evidence="كليو"),
            event("action_requested", scope | {"action": "message", "content": "Clio side photo"}),
            {
                "operation": "resolve_event",
                "target_operation_id": prior.keys["op4"],
                "resolution": "cancelled",
                "basis": "inferred",
            },
        ),
    )
    assert result.issues == ("unsupported_classification",) * 3
    assert result.automatic_review_safe
    assert not any(item.operation.operation == "resolve_event" for item in result.operations)


@pytest.mark.parametrize(
    "operation",
    [
        event("contact_directive", {"action": "message", "allowed": False}, modality="question"),
        event(
            "contact_directive", {"action": "message", "allowed": False}, evidence="not in source"
        ),
        event("action_requested", {"action": "call", "content": "Callback"}, modality="question"),
        event("quotation_request", {**PLAN, **NEW_QUOTE}, modality="question"),
        event("financing_inquiry", PLAN, modality="uncertain"),
        event("vehicle_comparison", {"vehicle_ids": ["missing-a", "missing-b"]}),
        fact("model", "Clio", PLAN | {"vehicle_id": "unknown"}),
        fact("model", "Clio", CAR, evidence="not in source"),
        {"operation": "unknown"},
    ],
)
def test_unresolved_safety_evidence_remains_blocking_alongside_a_benign_error(
    customer, output, operation
):
    message = customer("Pouvez-vous m'envoyer l'audio pour رونو كليو ?")
    result = ConversationAnalysis().submit(
        message,
        output(message, plan(), car(), fact("model", "Clio", CAR, evidence="كليو"), operation),
    )
    assert result.issues
    assert not result.automatic_review_safe


def test_inferred_consent_event_resolution_is_not_bookkeeping(customer, output):
    analysis = ConversationAnalysis()
    permission = customer("Vous pouvez m'écrire.")
    receipt = analysis.submit(
        permission,
        output(permission, event("contact_directive", {"action": "message", "allowed": True})),
    )
    later = customer("Je change d'avis.", "2")
    resolution = {
        "operation": "resolve_event",
        "target_operation_id": receipt.keys["op0"],
        "resolution": "cancelled",
        "basis": "inferred",
    }
    result = analysis.submit(later, output(later, resolution))
    assert result.issues
    assert not result.automatic_review_safe
