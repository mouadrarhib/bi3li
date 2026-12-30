"""The 61 independent offline checks, with the original messages and outcomes.

Only wire inputs and access to bound identifiers change for V2. No corpus, prompt,
projection helper or language detector supplies the expected state.
"""

import pytest

from app.customer_intelligence.contract import parse_output
from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.state import CustomerState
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


def send(analysis, mid, text, *items, speaker="customer", part="text", rev=1, reply=None, raw=None):
    message = Message(
        source_message_id=str(mid),
        source_part=part,
        revision=rev,
        text=text,
        speaker=speaker,
        reply_to=reply,
    )
    payload = encode(message, *items) if raw is None else raw
    result = analysis.submit(message, payload)
    return result, analysis.state, payload


@pytest.fixture
def analysis():
    return ConversationAnalysis()


def seed(analysis):
    result, _, _ = send(
        analysis,
        1,
        "Je cherche une Renault Clio.",
        plan(),
        car(),
        fact("model", "Clio", CAR),
        fact("brand", "Renault", CAR),
    )
    assert not result.issues
    return analysis, {"opportunity_id": result.keys["plan"], "vehicle_id": result.keys["car"]}


def quote(analysis):
    analysis, scope = seed(analysis)
    result, _, _ = send(
        analysis,
        2,
        "Je voudrais un devis pour la Clio.",
        event("quotation_request", {**scope, **NEW_QUOTE}),
    )
    assert not result.issues
    return analysis, {**scope, "quotation_id": result.keys["op0"]}


@pytest.mark.parametrize(
    "text,field,value",
    [
        ("J'habite à Meknès.", "city", "Meknès"),
        ("Je cherche une Ford Focus.", "model", "Focus"),
        ("Je regarde la Renault Clio.", "brand", "Renault"),
        ("Je cherche une Clio en boîte automatique.", "transmission", "automatic"),
        ("Je regarde la Clio diesel.", "fuel_type", "diesel"),
        ("Je paie comptant.", "payment_method", "cash"),
        ("Budget maximum 145 000 DH.", "budget_max", 145000),
        ("Je peux payer 3200 DH par mois.", "monthly_payment", 3200),
        ("Crédit sur 60 mois.", "financing_duration", 60),
        ("Je souhaite une reprise.", "has_trade_in", True),
    ],
)
def test_fact(analysis, text, field, value):
    declarations = []
    scope = {}
    if field in {"brand", "transmission", "fuel_type"}:
        analysis, scope = seed(analysis)
    elif field == "model":
        declarations, scope = [plan(), car()], CAR
    elif field != "city":
        declarations, scope = [plan()], PLAN
    if field in {"budget_max", "monthly_payment"}:
        scope = {**scope, **mad(3)}
    review, state, raw = send(analysis, 3, text, *declarations, fact(field, value, scope))
    parsed = parse_output(raw)
    assert not parsed.issues and not review.issues
    (proposal,) = [op for op in parsed.operations if op.operation == "set_fact"]
    if field == "city":
        stored = state.city
    elif "vehicle_id" in scope:
        vehicle = review.keys["car"] if field == "model" else scope["vehicle_id"]
        stored = state.vehicles[vehicle][field]
    else:
        stored = state.opportunities[review.keys["plan"]][field]
    assert stored.operation == proposal and stored.value == value


@pytest.mark.parametrize(
    "kind,text",
    [
        ("general_inquiry", "Est-elle disponible ?"),
        ("pricing_request", "Quel est le prix ?"),
        ("financing_inquiry", "Proposez-vous un crédit ?"),
        ("financing_blocked", "Ma banque refuse mon prêt."),
        ("financing_approved", "Ma banque a approuvé mon crédit."),
        ("deferred", "Je reporte mon achat."),
        ("ready_to_purchase", "Je confirme l’achat."),
        ("quotation_request", "Je souhaite un devis pour la Clio."),
        ("quotation_delivered", "Voici le devis Clio."),
        ("quotation_withdrawn", "J'annule le devis Clio."),
        ("call_requested", "Appelez-moi."),
        ("call_refused", "Ne me rappelez pas."),
    ],
)
def test_event(analysis, kind, text):
    analysis, scope = (
        quote(analysis)
        if kind in {"quotation_delivered", "quotation_withdrawn"}
        else seed(analysis)
    )
    if kind.startswith("call_"):
        scope = {}
    if kind == "quotation_request":
        scope = {**scope, **NEW_QUOTE}
    speaker = "salesperson" if kind == "quotation_delivered" else "customer"
    result, state, raw = send(analysis, 3, text, event(kind, scope), speaker=speaker)
    parsed = parse_output(raw)
    assert not parsed.issues and not result.issues
    (proposal,) = parsed.operations
    if kind.startswith("call_"):
        assert state.directives["call"].operation == proposal
        assert state.calls_allowed == (kind == "call_requested") == ("call" in state.drafts)
    elif kind == "quotation_request":
        q = state.quotations[result.keys["op0"]]
        assert (
            q.status == "open" and q.request.operation == proposal and "quotation" in state.drafts
        )
    elif kind.startswith("quotation_"):
        q = state.quotations[scope["quotation_id"]]
        assert q.status == ("fulfilled" if kind == "quotation_delivered" else "withdrawn")
        assert q.resolution.operation == proposal and q.request.source_message_id == "2"
        assert not state.drafts
    else:
        assert [s.operation for s in state.signals] == [proposal]


@pytest.mark.parametrize("stage", ["explicit", "manual locked", "manual cleared", "equivalent"])
def test_city_correction(analysis, stage):
    first, _, _ = send(analysis, 1, "J'habite à Rabat.", fact("city", "Rabat"))
    text = (
        "Je me suis trompé de ville. J'habite à Salé."
        if stage == "equivalent"
        else "Correction : j'habite à Salé."
    )
    second, state, _ = send(
        analysis,
        2,
        text,
        fact("city", "Salé", operation="correct_fact", target_operation_id=first.keys["op0"]),
    )
    assert state.city.value == "Salé" and not state.conflicts
    assert state.city.source_message_id == "2" and customer_summary(state) == "City: Salé"
    if stage in {"explicit", "equivalent"}:
        return
    analysis.set_manual_city("Agadir")
    _, state, _ = send(
        analysis,
        3,
        "Correction : j'habite à Fès.",
        fact("city", "Fès", operation="correct_fact", target_operation_id=second.keys["op0"]),
    )
    assert state.city.value == "Agadir" and [v.value for v in state.conflicts] == ["Fès"]
    if stage == "manual cleared":
        analysis.set_manual_city(None)
        _, state, _ = send(
            analysis,
            4,
            "Correction : j'habite à Oujda.",
            fact("city", "Oujda", operation="correct_fact", target_operation_id=second.keys["op0"]),
        )
        assert state.city.value is None and "Oujda" not in customer_summary(state)


def test_budget_replacement_with_both_amounts(analysis):
    first, _, _ = send(
        analysis,
        1,
        "Mon budget maximum est de 170000 MAD.",
        plan(),
        fact("budget_max", 170000, {**PLAN, **mad(1)}),
    )
    owner = first.keys["plan"]
    result, state, _ = send(
        analysis,
        2,
        "Correction : mon budget maximum est de 155000 MAD au lieu de 170000 MAD.",
        fact(
            "budget_max",
            155000,
            {"opportunity_id": owner, **mad(2)},
            operation="correct_fact",
            target_operation_id=first.keys["op1"],
            evidence="mon budget maximum est de 155000 MAD",
        ),
    )
    assert not result.issues and state.opportunities[owner]["budget_max"].value == 155000


def test_replace_transcript(analysis):
    analysis, target = quote(analysis)
    baseline = analysis.state
    _, cancelled, _ = send(
        analysis,
        3,
        "Annulez le devis Clio.",
        event("quotation_withdrawn", target),
        part="voice_transcript",
    )
    assert not cancelled.drafts
    _, state, _ = send(analysis, 3, "N'annulez pas le devis Clio.", part="voice_transcript", rev=2)
    assert state == baseline


@pytest.mark.parametrize(
    "first,second",
    [
        (
            ("Ma banque refuse le prêt.", "financing_blocked"),
            ("Ma banque a approuvé le prêt.", "financing_approved"),
        ),
        (("Je suis prêt à acheter.", "ready_to_purchase"), ("Pas maintenant.", "deferred")),
    ],
)
def test_reversal(analysis, first, second):
    result, state, _ = send(analysis, 1, first[0], plan(), event(first[1], PLAN))
    assert [s.kind for s in state.signals] == [first[1]]
    _, state, _ = send(
        analysis, 2, second[0], event(second[1], {"opportunity_id": result.keys["plan"]})
    )
    assert [s.kind for s in state.signals] == [second[1]]
    if second[1] == "deferred":
        assert lead_score(state) == 0


CONSENT = [
    ("Appelez-moi.", [event("call_requested")], True),
    ("Mat3ayetch liya.", [event("call_refused")], False),
    ("Wakha", [], False),
    ("اتصل بي من فضلك", [event("call_requested")], True),
    ("Je retire mon autorisation de m’appeler.", [event("call_refused")], False),
]


@pytest.mark.parametrize("turn", range(1, 6))
def test_consent_sequence(analysis, turn):
    analysis, target = quote(analysis)
    initial = lead_score(analysis.state)
    for mid, (text, items, allowed) in enumerate(CONSENT[:turn], 3):
        result, state, _ = send(analysis, mid, text, *items)
        assert not result.issues and state.calls_allowed is allowed
        assert ("call" in state.drafts) == allowed and lead_score(state) == initial
        assert state.quotations[target["quotation_id"]].request.source_message_id == "2"


@pytest.mark.parametrize("turn", range(3, 8))
def test_vehicle_sequence(analysis, turn):
    analysis, clio = quote(analysis)
    owner = {"opportunity_id": clio["opportunity_id"]}
    new = {**owner, "vehicle_id": {"local": "car"}}
    result, state, _ = send(
        analysis,
        3,
        "Je souhaite un devis pour la Dacia Sandero.",
        car(owner),
        fact("model", "Sandero", new),
        fact("brand", "Dacia", new),
        event("quotation_request", {**new, **NEW_QUOTE}),
    )
    sandero = {**owner, "vehicle_id": result.keys["car"], "quotation_id": result.keys["op3"]}
    q1, q2 = clio["quotation_id"], sandero["quotation_id"]
    assert {key: q.request.source_message_id for key, q in state.quotations.items()} == {
        q1: "2",
        q2: "3",
    }
    assert state.quotations[q2].request.vehicle_id == sandero["vehicle_id"]
    if turn == 3:
        return
    _, state, _ = send(
        analysis, 4, "Annulez uniquement le devis Clio.", event("quotation_withdrawn", clio)
    )
    assert {k: q.status for k, q in state.quotations.items()} == {q1: "withdrawn", q2: "open"}
    if turn == 4:
        return
    _, state, _ = send(
        analysis,
        5,
        "Voici le devis.",
        event("quotation_delivered", sandero),
        speaker="salesperson",
        reply="3",
    )
    assert state.quotations[q2].status == "fulfilled" and state.quotations[q1].status == "withdrawn"
    if turn == 5:
        return
    for mid, target, text, monthly, duration in [
        (
            6,
            sandero,
            "Pour la Sandero, je choisis le crédit : 3250 DH par mois sur 48 mois.",
            3250,
            48,
        ),
        (7, clio, "Je choisis le crédit pour la Clio : 3100 DH par mois sur 36 mois.", 3100, 36),
    ]:
        scope = {**owner, "vehicle_id": target["vehicle_id"]}
        result, state, _ = send(
            analysis,
            mid,
            text,
            fact("monthly_payment", monthly, {**scope, **mad(mid)}),
            fact("financing_duration", duration, scope),
            fact("payment_method", "financing", scope),
        )
        assert not result.issues and not state.opportunities[clio["opportunity_id"]]
        fields = state.vehicles[target["vehicle_id"]]
        assert (
            fields["monthly_payment"].value == monthly
            and fields["financing_duration"].value == duration
        )
        assert fields["payment_method"].value == "financing"
        assert state.vehicles[sandero["vehicle_id"]]["monthly_payment"].value == 3250
        if mid == 6:
            assert "monthly_payment" not in state.vehicles[clio["vehicle_id"]]
        if mid == turn:
            return


def test_two_requests_in_one_turn(analysis):
    t1 = "Je voudrais un devis pour la Renault Clio."
    t2 = "Je voudrais un devis pour la Dacia Sandero."
    items = [plan()]
    for name, text, start in (("Clio", t1, 0), ("Sandero", t2, len(t1) + 1)):
        scope = {**PLAN, "vehicle_id": {"local": name}}
        items.extend(
            [
                car(operation_id=name, evidence=text, evidence_start=start),
                fact("model", name, scope, evidence=text),
                event("quotation_request", {**scope, **NEW_QUOTE}, evidence=text),
            ]
        )
    result, state, _ = send(analysis, 1, f"{t1} {t2}", *items)
    assert not result.issues and len(state.quotations) == 2
    assert {
        state.vehicles[q.request.vehicle_id]["model"].value for q in state.quotations.values()
    } == {"Clio", "Sandero"}


@pytest.mark.parametrize(
    "change",
    [
        {"source_message_id": "old"},
        {"source_part": "voice_transcript"},
        {"revision": 2},
        {"evidence": "Different text"},
        {"evidence": ""},
    ],
)
def test_invalid_citation(analysis, change):
    result, state, _ = send(
        analysis,
        1,
        "Quel est le prix ?",
        plan(),
        event("pricing_request", PLAN, **change),
    )
    assert result.issues and state == CustomerState()


@pytest.mark.parametrize(
    "text,items,speaker",
    [
        (
            "Je cherche une Renault Clio.",
            [plan(), car(), fact("model", "Clio", CAR)],
            "salesperson",
        ),
        ("J'habite à Agadir.", [fact("city", "Fès")], "customer"),
        (
            "Budget maximum 200000 DH.",
            [plan(), fact("budget_max", True, {**PLAN, **mad(1)})],
            "customer",
        ),
        (
            "Quel est le prix ?",
            [plan(), event("quotation_request", {**PLAN, **NEW_QUOTE}, modality="question")],
            "customer",
        ),
        (
            "J'habite à Rabat. Je vis à Tanger.",
            [fact("city", "Rabat"), fact("city", "Tanger")],
            "customer",
        ),
        (
            "Si ma banque approuve le crédit, je vous rappellerai.",
            [plan(), event("financing_approved", PLAN, modality="hypothetical")],
            "customer",
        ),
        (
            "Mon frère a payé cash.",
            [plan(), fact("payment_method", "cash", PLAN, subject="third_party")],
            "customer",
        ),
    ],
)
def test_invalid_claim(analysis, text, items, speaker):
    result, state, _ = send(analysis, 1, text, *items, speaker=speaker)
    assert result.issues and state == CustomerState()


def test_untrusted_decisions(analysis):
    raw = '{"schema_version":"2","operations":[],"lead_score":100,"summary":"Approved","drafts":["call"]}'
    result, state, _ = send(analysis, 1, "Merci.", raw=raw)
    assert (
        result.issues
        and not customer_summary(state)
        and not state.drafts
        and lead_score(state) == 0
    )


def test_malformed(analysis):
    result, state, _ = send(analysis, 1, "Merci.", raw='{"events":[')
    assert result.issues and state == CustomerState()


def test_partial_valid(analysis):
    result, state, _ = send(
        analysis,
        1,
        "J'habite à Fès.",
        plan(),
        car(),
        fact("city", "Fès"),
        fact("model", "Clio", CAR),
        event("quotation_request", {**CAR, **NEW_QUOTE}, evidence="devis"),
    )
    assert (
        state.city.value == "Fès" and not state.vehicles and not state.signals and not state.drafts
    )
    assert not state.opportunities and len(result.issues) == 2


@pytest.mark.parametrize("mode", ["exact", "different payload", "changed text"])
def test_duplicate_delivery(analysis, mode):
    text = "Quel est le prix ?"
    first, baseline, raw = send(analysis, 1, text, plan(), event("pricing_request", PLAN))
    if mode == "changed text":
        with pytest.raises(ValueError):
            send(analysis, 1, "Autre texte.")
        assert analysis.state == baseline
        return
    result, state, _ = send(
        analysis,
        1,
        text,
        plan(),
        event("quotation_request", {**PLAN, **NEW_QUOTE}),
        raw=raw if mode == "exact" else None,
    )
    assert (
        state == baseline
        and result == first
        and len(state.signals) == 1
        and lead_score(state) == 15
    )


def test_repeated_atom(analysis):
    _, state, _ = send(
        analysis,
        1,
        "Quel est le prix ?",
        plan(),
        event("pricing_request", PLAN),
        event("pricing_request", PLAN),
    )
    assert len(state.signals) == 1 and lead_score(state) == 15


def test_stale_voice_replay(analysis):
    send(analysis, 1, "Appelez-moi.", event("call_requested"), part="voice_transcript")
    send(analysis, 1, "Ne me rappelez pas.", event("call_refused"), part="voice_transcript", rev=2)
    with pytest.raises(ValueError):
        send(analysis, 1, "Appelez-moi.", event("call_requested"), part="voice_transcript")
    assert analysis.state.calls_allowed is False
