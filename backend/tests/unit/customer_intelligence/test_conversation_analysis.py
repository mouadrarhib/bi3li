from unittest.mock import Mock

import pytest

from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.provider import ExtractionError
from app.customer_intelligence.service import ConversationAnalysis
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, mad, plan


def request(analysis, customer, output, name="Clio", mid="1"):
    message = customer(f"Un devis Renault {name} svp.", mid)
    existing = next(iter(analysis.state.opportunities), None)
    parent = {"opportunity_id": existing} if existing else PLAN
    scope = {**CAR, **parent}
    raw = output(
        message,
        *([] if existing else [plan()]),
        car(parent),
        event("quotation_request", {**scope, **NEW_QUOTE}, operation_id="quote"),
        fact("brand", "Renault", scope),
        fact("model", name, scope),
    )
    result = analysis.submit(message, raw)
    assert not result.issues
    return message, {
        "opportunity_id": existing or result.keys["plan"],
        "vehicle_id": result.keys["car"],
        "quotation_id": result.keys["quote"],
    }


def test_empty_operations_never_generate_changes_from_wording(customer, output):
    for populated in (False, True):
        analysis = ConversationAnalysis()
        if populated:
            request(analysis, customer, output)
            consent = customer("Appelez-moi.", "2")
            analysis.submit(consent, output(consent, event("call_requested")))
        before = analysis.state
        for mid, (text, speaker) in enumerate(
            [
                ("Mat3ayetch liya.", "customer"),
                ("اتصل بي من فضلك", "customer"),
                ("Annulez le devis Clio. Je suis prêt à acheter.", "customer"),
                ("Voici le devis Clio.", "salesperson"),
                (
                    "Correction : Rabat. Budget maximum 160000 MAD. Un devis Sandero svp.",
                    "customer",
                ),
            ],
            3,
        ):
            message = customer(text, str(mid), speaker=speaker)
            review = analysis.submit(message, '{"schema_version":"2","operations":[]}')
            assert not review.operations and not review.issues
            assert analysis.state == before
            assert customer_summary(analysis.state) == customer_summary(before)
            assert analysis.state.drafts == before.drafts and lead_score(
                analysis.state
            ) == lead_score(before)


def test_call_refusal_and_ack_cannot_reissue_a_quote_or_inflate_engagement(customer, output):
    analysis = ConversationAnalysis()
    original, target = request(analysis, customer, output)
    score = lead_score(analysis.state)
    assert score == 32
    for mid, text in enumerate(["Mat3ayetch liya.", "Wakha", "3ayet lia 3afak."], 2):
        message = customer(text, str(mid))
        consent = {2: [event("call_refused")], 4: [event("call_requested")]}
        result = analysis.submit(
            message,
            output(
                message,
                *consent.get(mid, []),
                event("quotation_request", target, modality="historical"),
                event(
                    "general_inquiry",
                    {"opportunity_id": target["opportunity_id"]},
                    basis="inferred",
                ),
                event(
                    "ready_to_purchase",
                    {"opportunity_id": target["opportunity_id"]},
                    modality="uncertain",
                ),
                event("quotation_request", target, source_message_id="1"),
                {
                    "operation": "decide",
                    "lead_score": 100,
                    "summary": "Customer will buy immediately.",
                    "follow_ups": ["call"],
                },
            ),
        )
        state = analysis.state
        assert result.issues
        assert (
            state.quotations[target["quotation_id"]].request.source_message_id
            == original.source_message_id
        )
        assert state.drafts == ({"quotation", "call"} if mid == 4 else {"quotation"})
        assert state.calls_allowed == (mid == 4)
        assert lead_score(state) == score
        assert "immediately" not in customer_summary(state)


def test_missing_fields_never_clear_state_or_move_quote_between_vehicles(customer, output):
    analysis = ConversationAnalysis()
    _, clio = request(analysis, customer, output)
    _, express = request(analysis, customer, output, "Express", "2")
    for index, (text, item) in enumerate(
        [
            (
                "Je vais envoyer le devis Clio demain.",
                event("quotation_delivered", clio, modality="planned"),
            ),
            (
                "Voici le devis de la Renault Captur.",
                event("quotation_delivered", {**clio, "vehicle_id": "unknown"}),
            ),
            ("Voici le devis.", event("quotation_delivered")),
            (
                "Voici le devis Clio et Express.",
                event("quotation_delivered", {**clio, "vehicle_id": express["vehicle_id"]}),
            ),
        ],
        3,
    ):
        message = customer(text, str(index), speaker="salesperson")
        assert analysis.submit(message, output(message, item)).issues
        assert all(q.status == "open" for q in analysis.state.quotations.values())
    message = customer("Voici le devis Clio.", "7", speaker="salesperson")
    analysis.submit(message, output(message, event("quotation_delivered", clio)))
    assert analysis.state.quotations[clio["quotation_id"]].status == "fulfilled"
    assert analysis.state.quotations[express["quotation_id"]].status == "open"
    assert [s.source_message_id for s in analysis.state.active_signals] == ["2"]


def test_voice_revision_removes_superseded_events_even_when_new_completion_is_invalid(
    customer, output
):
    analysis = ConversationAnalysis()
    _, target = request(analysis, customer, output)
    before = analysis.state
    voice = customer("Annulez le devis Clio.", "2", source_part="voice_transcript")
    analysis.submit(voice, output(voice, event("quotation_withdrawn", target)))
    assert not analysis.state.drafts
    assert lead_score(analysis.state) < lead_score(before)
    corrected = voice.model_copy(update={"text": "N'annulez pas le devis Clio.", "revision": 2})
    assert analysis.submit(corrected, output(voice, event("quotation_request", target))).issues
    assert analysis.state == before
    with pytest.raises(ValueError, match="Stale"):
        analysis.submit(voice, output(voice, event("quotation_withdrawn", target)))


def test_revision_is_replayed_in_place_and_duplicate_delivery_never_calls_provider(
    customer, output
):
    provider = Mock()
    analysis = ConversationAnalysis()
    first, _ = request(analysis, customer, output)
    voice = customer("Merci", "2", source_part="voice_transcript")
    analysis.submit(voice, output(voice))
    refusal = customer("Ne me rappelez pas.", "3")
    analysis.submit(refusal, output(refusal, event("call_refused")))
    revised = voice.model_copy(update={"text": "Rappelez-moi.", "revision": 2})
    provider.extract.return_value = output(revised, event("call_requested"))
    analysis.analyze(revised, provider)
    analysis.analyze(revised, provider)
    provider.extract.assert_called_once_with(revised, (first,))
    assert analysis.state.calls_allowed is False
    assert "call" not in analysis.state.drafts


@pytest.mark.parametrize("manual", [True, False])
def test_correct_automated_city_but_keep_manual_confirmation(customer, output, manual):
    analysis = ConversationAnalysis()
    first = customer("J'habite à Rabat.")
    prior = analysis.submit(first, output(first, fact("city", "Rabat")))
    if manual:
        analysis.set_manual_city("Rabat")
    second = customer("Correction : j'habite à Salé, plus à Rabat.", "2")
    analysis.submit(
        second,
        output(
            second,
            fact("city", "Salé", operation="correct_fact", target_operation_id=prior.keys["op0"]),
            fact("city", "Rabat", modality="historical"),
            {"summary": "City: Paris"},
        ),
    )
    assert customer_summary(analysis.state) == ("City: Rabat" if manual else "City: Salé")
    assert [f.value for f in analysis.state.conflicts] == (["Salé"] if manual else [])


def test_manual_clear_is_protected_and_unmarked_conflicts_do_not_overwrite(customer, output):
    analysis = ConversationAnalysis()
    for index, city in enumerate(["Fès", "Rabat"], 1):
        message = customer(f"J'habite à {city}.", str(index))
        analysis.submit(message, output(message, fact("city", city)))
    assert customer_summary(analysis.state) == "City: Fès"
    assert analysis.state.conflicts[0].value == "Rabat"
    analysis.set_manual_city(None)
    correction = customer("Correction : je vis à Tanger.", "3")
    analysis.submit(correction, output(correction, fact("city", "Tanger")))
    assert not customer_summary(analysis.state)


def test_provider_failure_has_no_authority_and_can_be_retried(customer, output):
    analysis = ConversationAnalysis()
    message = customer("Appelez-moi.")
    analysis.submit(message, output(message, event("call_requested")))
    assert analysis.state.drafts == {"call"}
    provider = Mock()
    provider.extract.side_effect = ExtractionError()
    refusal = customer("Ne me rappelez pas.", "2")
    result = analysis.analyze(refusal, provider)
    assert result.issues == ("provider_unavailable",)
    assert analysis.state.calls_allowed is True and analysis.state.drafts == {"call"}
    analysis.submit(refusal, output(refusal, event("call_refused")))
    assert analysis.state.calls_allowed is False and not analysis.state.drafts


def test_reply_context_cannot_substitute_for_ownership(customer, output):
    analysis = ConversationAnalysis()
    _, target = request(analysis, customer, output)
    for mid, text in enumerate(
        [
            "Voici le devis pour la Renault Captur.",
            "La Clio arrive demain. Voici le devis Captur.",
        ],
        2,
    ):
        message = customer(text, str(mid), speaker="salesperson", reply_to="1")
        invalid = {**target, "vehicle_id": "unknown"}
        assert analysis.submit(
            message, output(message, event("quotation_delivered", invalid))
        ).issues
        assert analysis.state.quotations[target["quotation_id"]].status == "open"
    delivery = customer("Voici le devis.", "4", speaker="salesperson", reply_to="1")
    analysis.submit(delivery, output(delivery, event("quotation_delivered", target)))
    assert analysis.state.quotations[target["quotation_id"]].status == "fulfilled"


def test_deferral_and_funding_reversal_supersede_old_sales_signals(customer, output):
    analysis = ConversationAnalysis()
    for mid, (text, kind) in enumerate(
        [
            ("Je suis prêt à acheter.", "ready_to_purchase"),
            ("Ma banque a approuvé le crédit.", "financing_approved"),
            ("Ma banque refuse le crédit.", "financing_blocked"),
            ("Pas maintenant.", "deferred"),
        ],
        1,
    ):
        message = customer(text, str(mid))
        if mid == 1:
            first = analysis.submit(message, output(message, plan(), event(kind, PLAN)))
        else:
            analysis.submit(
                message, output(message, event(kind, {"opportunity_id": first.keys["plan"]}))
            )
        if mid == 2:
            assert lead_score(analysis.state) == 38
    assert lead_score(analysis.state) == 0
    assert customer_summary(analysis.state) == "Customer reports financing declined\nPurchase deferred"


def test_summary_renders_only_current_supported_facts_with_units(customer, output):
    analysis = ConversationAnalysis()
    message = customer("Je cherche une Ford Focus, budget maximum 190000 MAD.")
    raw = output(
        message,
        plan(),
        car(),
        fact("brand", "Ford", CAR),
        fact("model", "Focus", CAR),
        fact("budget_max", 190000, {**PLAN, **mad(1)}),
        fact("monthly_payment", 190000, {**PLAN, **mad(1)}, basis="inferred"),
        fact("fuel_type", "diesel", CAR, evidence="diesel"),
        {"summary": "Call this customer about diesel financing."},
    )
    analysis.submit(message, raw)
    assert (
        customer_summary(analysis.state)
        == "Purchase: budget up to 190,000 MAD\nVehicle: Ford Focus"
    )


def test_generic_quote_request_does_not_guess_a_model(customer, output):
    analysis = ConversationAnalysis()
    message = customer("Je voudrais un devis.")
    analysis.submit(
        message, output(message, plan(), event("quotation_request", {**PLAN, **NEW_QUOTE}))
    )
    assert not analysis.state.vehicles
    assert analysis.state.drafts == {"quotation"}
    assert "Quotation: open" in customer_summary(analysis.state)


def test_short_request_does_not_require_an_invented_brand(customer, output):
    analysis = ConversationAnalysis()
    message = customer("Un devis pour la Clio svp.")
    analysis.submit(
        message,
        output(
            message,
            plan(),
            car(),
            fact("model", "Clio", CAR),
            fact("brand", "Renault", CAR),
            event("quotation_request", {**CAR, **NEW_QUOTE}),
        ),
    )
    assert customer_summary(analysis.state) == "Vehicle: Clio\nQuotation (Clio): open"
