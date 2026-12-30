import pytest

from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.state import CustomerState
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, mad, plan


@pytest.mark.parametrize(
    "change",
    [
        {"source_message_id": "history"},
        {"source_part": "text"},
        {"revision": 1},
        {"evidence": "Un autre devis"},
        {"evidence": "Tanger.", "modality": "uncertain"},
        {"evidence": " "},
    ],
)
def test_even_true_claims_require_the_current_source_and_relevant_quote(customer, output, change):
    message = customer("Je voudrais un devis à Tanger.", source_part="voice_transcript", revision=2)
    raw = output(message, plan(), event("quotation_request", {**PLAN, **NEW_QUOTE}, **change))
    result = ConversationAnalysis().submit(message, raw)
    assert not result.operations and result.issues


@pytest.mark.parametrize(
    ("text", "kind", "classification"),
    [
        ("Ch7al taman ?", "quotation_request", {"modality": "question"}),
        ("Non merci, je ne veux pas de devis.", "quotation_request", {"modality": "negated"}),
        ("N'annulez pas le devis.", "quotation_withdrawn", {"modality": "negated"}),
        ("Annulez l'appel concernant le devis.", "quotation_withdrawn", {"basis": "inferred"}),
        ("J'ai déjà reçu le devis.", "quotation_request", {"modality": "historical"}),
        (
            "Mon frère demande un devis pour une Clio.",
            "quotation_request",
            {"subject": "third_party"},
        ),
        ("Il m'a dit « je voudrais un devis ».", "quotation_request", {"modality": "quoted"}),
        ("3ayet lia 3afak.", "quotation_request", {"basis": "inferred"}),
        ("Mat3ayetch liya.", "call_requested", {"modality": "negated"}),
        ("Wakha", "call_requested", {"modality": "uncertain"}),
        ("Ah", "ready_to_purchase", {"confidence_score": 0.3}),
        ("Je ne suis pas prêt à acheter.", "ready_to_purchase", {"modality": "negated"}),
        ("واش كاين الكريدي؟", "financing_blocked", {"modality": "question"}),
        ("Merci", "general_inquiry", {"basis": "inferred"}),
        ("Je suis disponible demain.", "general_inquiry", {"subject": "unknown"}),
        ("Je vais envoyer le devis demain.", "quotation_delivered", {"modality": "planned"}),
    ],
)
def test_matching_message_id_and_verbatim_text_are_insufficient(
    customer, output, text, kind, classification
):
    analysis = ConversationAnalysis()
    first = customer("Devis")
    prior = analysis.submit(
        first, output(first, plan(), event("quotation_request", {**PLAN, **NEW_QUOTE}))
    )
    scope = {"opportunity_id": prior.keys["plan"]}
    if kind == "quotation_request":
        scope.update(NEW_QUOTE)
    elif kind.startswith("quotation_"):
        scope["quotation_id"] = prior.keys["op1"]
    elif kind.startswith("call_"):
        scope = {}
    before = analysis.state
    message = customer(
        text, "2", speaker="salesperson" if kind == "quotation_delivered" else "customer"
    )
    result = analysis.submit(message, output(message, event(kind, scope, **classification)))
    assert not result.operations and result.issues and analysis.state == before


@pytest.mark.parametrize(
    ("text", "item"),
    [
        (
            "Correction : j'habite à Fès, plus à Rabat.",
            fact("city", "Rabat", modality="historical"),
        ),
        ("Je passe à Fès pour le travail.", fact("city", "Fès", basis="inferred")),
        (
            "Budget maximal 15000 ou 17000 euros.",
            fact("budget_max", 17000, {**PLAN, **mad(1), "currency": "EUR"}),
        ),
        ("Budget maximum 180000 DH.", fact("budget_max", 18000, {**PLAN, **mad(2)})),
        (
            "Budget maximum 2500 DH par mois.",
            fact("budget_max", 2500, {**PLAN, **mad(1)}, basis="inferred"),
        ),
        ("Avec le crédit ?", fact("payment_method", "financing", PLAN, modality="question")),
        ("Je veux une voiture sans reprise.", fact("has_trade_in", True, PLAN, modality="negated")),
        ("Je cherche une Toyota Yaris.", fact("model", "Corolla", CAR)),
        ("Je veux un devis.", fact("model", "devis", CAR, modality="uncertain")),
        ("Je regarde la Renault Clio.", fact("model", "Renault", CAR, basis="inferred")),
        (
            "Je n'ai pas demandé de devis pour une Toyota Yaris.",
            fact("model", "Yaris", CAR, modality="reported"),
        ),
        ("Je ne veux pas de Toyota Yaris.", fact("model", "Yaris", CAR, modality="negated")),
        ("Avec reprise ou sans reprise ?", fact("has_trade_in", False, PLAN, modality="question")),
        (
            "Budget maximum 15000 ou 17000 DH.",
            fact("budget_max", 17000, {**PLAN, **mad(1)}, modality="uncertain"),
        ),
    ],
)
def test_wrong_facts_cannot_become_state(customer, output, text, item):
    message = customer(text)
    declarations = []
    if "opportunity_id" in item["fact"]:
        declarations.append(plan())
    if "vehicle_id" in item["fact"]:
        declarations.append(car())
    analysis = ConversationAnalysis()
    result = analysis.submit(message, output(message, *declarations, item))
    assert result.issues and not result.operations and analysis.state == CustomerState()


def test_distinct_contradictory_values_are_quarantined_regardless_of_order(customer, output):
    message = customer("J'habite à Fès. Je vis à Marrakech. Quel prix ?")
    facts = [fact("city", name) for name in ("Fès", "Marrakech")]
    for order in (facts, facts[::-1]):
        raw = output(message, plan(), *order, *[event("pricing_request", PLAN)] * 2)
        analysis = ConversationAnalysis()
        result = analysis.submit(message, raw)
        assert not analysis.state.city
        assert set(result.issues) == {"contradictory_operations", "duplicate_operation"}
        assert [s.kind for s in analysis.state.signals] == ["pricing_request"]


def test_seller_fulfillment_survives_unrelated_unsupported_customer_claims(customer, output):
    analysis = ConversationAnalysis()
    first = customer("Devis Clio.")
    initial = analysis.submit(
        first, output(first, plan(), car(), event("quotation_request", {**CAR, **NEW_QUOTE}))
    )
    vehicle = {"opportunity_id": initial.keys["plan"], "vehicle_id": initial.keys["car"]}
    message = customer("Voici le devis de la Renault Clio.", "2", speaker="salesperson")
    raw = output(
        message,
        fact("model", "Clio", vehicle),
        event("quotation_request", {**vehicle, **NEW_QUOTE}),
        event("ready_to_purchase", vehicle),
        event("quotation_delivered", {**vehicle, "quotation_id": initial.keys["op2"]}),
    )
    result = analysis.submit(message, raw)
    assert [item.kind for item in result.operations] == ["quotation_delivered"]
    assert len(result.issues) == 3 and not analysis.state.drafts


@pytest.mark.parametrize("text", ["Mat3ayetch liya.", "ما تعيطش ليا", "Ne me rappelez pas."])
def test_broken_json_never_synthesizes_an_opt_out(customer, text):
    message = customer(text)
    analysis = ConversationAnalysis()
    result = analysis.submit(message, "broken")
    assert result.issues and not result.operations and analysis.state == CustomerState()
