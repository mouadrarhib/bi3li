import json
import re
from uuid import uuid4

import httpx
import pytest

from app.customer_intelligence.provider import DeepSeekExtractor
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.v3 import adapt
from app.customer_intelligence.v3_context import snapshot
from app.customer_intelligence.v3_prompt import V3_PROMPT
from app.customer_intelligence.v3_schema import Extraction
from app.customer_intelligence.views import reference_catalog
from tests.unit.customer_intelligence.wire import CAR, car, encode, event, fact, plan


def raw(text, *items):
    base = {"by": "customer", "q": text, "mode": "asserted", "p": 0.97}
    return json.dumps(
        {
            "v": 3,
            "items": [
                (base | {"q": item["model"]} if item.get("model") else base) | item
                for item in items
            ],
        },
        ensure_ascii=False,
    )


def submit(analysis, message, *items):
    source = analysis.prepare_extraction(message)
    bound = snapshot(message, source.history, reference_catalog(source.state), [])
    wire = adapt(raw(message.text, *items), bound).wire
    assert wire
    return analysis.submit(message, wire)


PLAN = {"type": "opportunity"}
MODEL = {"type": "vehicle", "on": "n1", "model": "ماستر"}


def test_fleet_and_banking_prompt_examples_compile_with_distinct_owners(customer):
    examples = re.findall(r'With no prior state, for "([^"]+)":\n(\{"v":3,.*\})', V3_PROMPT)
    assert len(examples) == 2
    states = []
    for text, response in examples:
        message = customer(text)
        Extraction.model_validate_json(response)
        compiled = adapt(response, snapshot(message, (), {}, []))
        analysis = ConversationAnalysis()
        receipt = analysis.submit(message, compiled.proposals)
        assert not receipt.issues and compiled.rejected(receipt.keys) == []
        states.append(analysis.state)

    fleet, banking = states
    (order,) = fleet.opportunities.values()
    assert order["quantity"].value == 4
    assert {
        vehicle["model"].value: (vehicle["quantity"].value, vehicle["intended_usage"].value)
        for vehicle in fleet.vehicles.values()
    } == {"Kumo": (2, "collecte"), "Luma": (2, "chantier")}
    (purchase,) = banking.opportunities.values()
    (vehicle,) = banking.vehicles.values()
    assert purchase["financing_application_status"].value == "not_submitted"
    assert "financing_application_status" not in vehicle
    assert banking.profile["bank_relationship"].value == "Banque Sillage"
    assert banking.profile["bank_account_activity"].value == "active"


def test_full_vehicle_quote_preserved_with_distinct_literal_anchors(customer):
    msg = customer("Je compare Palma et Dune.")
    a = ConversationAnalysis()
    receipt = submit(
        a,
        msg,
        PLAN,
        *({"type": "vehicle", "model": name, "q": msg.text} for name in ("Palma", "Dune")),
    )
    assert len(a.state.vehicles) == 2
    assert set(a.state.vehicle_owners.values()) == {receipt.keys["n1"]}
    for key, fields in a.state.vehicles.items():
        fact = fields["model"]
        assert fact.operation.evidence == msg.text
        assert a.state.history[key].operation.evidence_start == msg.text.index(fact.value)


@pytest.mark.parametrize(
    "text,quote,start",
    [
        ("Pampa", "La Pampa", None),
        ("La Pampa", "La Pampa", 1),
        ("La Pampa et Pampa", "La Pampa et Pampa", None),
        ("La Pampa, La Pampa", "La Pampa", None),
    ],
)
def test_larger_vehicle_quote_must_bind_unambiguously(customer, text, quote, start):
    msg = customer(text)
    vehicle = {"type": "vehicle", "model": "Pampa", "q": quote, "start": start}
    result = adapt(raw(text, vehicle), snapshot(msg, (), {}, []))
    assert result.wire is None and not result.proposals.operations


def test_only_fixed_scope_facts_can_omit_a_unique_new_owner(customer):
    msg = customer("Pampa rouge pour livraison, apport 25000 MAD")
    a = ConversationAnalysis()
    vehicle = {"type": "vehicle", "model": "Pampa"}
    color = {"type": "fact", "field": "color", "value": "rouge"}
    usage = {"type": "fact", "field": "intended_usage", "value": "livraison"}
    money = {"type": "fact", "field": "down_payment", "value": 25000, "currency": "MAD"}
    r = submit(a, msg, vehicle, color, usage | {"on": "n1"})
    assert a.state.vehicles[r.keys["n1"]]["color"].value == "rouge"
    assert a.state.vehicles[r.keys["n1"]]["intended_usage"].value == "livraison"
    for claim in (money, usage, color | {"on": "v1"}, usage | {"on": "o1"}, color | {"on": "n9"}):
        result = adapt(raw(msg.text, vehicle, claim), snapshot(msg, (), {}, []))
        receipt = ConversationAnalysis().submit(msg, result.proposals)
        assert receipt.issues and result.rejected(receipt.keys) == [1]


@pytest.mark.parametrize(
    "claim",
    [
        {"field": "quantity", "value": 0, "on": "n1"},
        {"field": "quantity", "value": True, "on": "n1"},
        {"field": "quantity", "value": 3},
        {"field": "quantity", "value": 3, "on": "n1", "mode": "question"},
        {"field": "sales_stage", "value": "won", "on": "n1"},
        {"field": "lender_decision", "value": "approved", "on": "n1"},
        {"field": "financing_eligibility", "value": "eligible", "on": "n1"},
        {"field": "salesperson_reported_progress", "value": "3 Express", "on": "n1"},
        {"field": "bank_relationship", "value": "Unsupported bank"},
        {"field": "eligibility_support", "value": "Unsupported contract", "on": "n1"},
    ],
)
def test_incomplete_or_unsupported_observations_cannot_fill_fiche_fields(customer, claim):
    message = customer("3 Express ?")
    compiled = adapt(raw(message.text, PLAN, {"type": "fact"} | claim),
                     snapshot(message, (), {}, []))
    analysis = ConversationAnalysis()
    receipt = analysis.submit(message, compiled.proposals)
    assert receipt.issues and compiled.rejected(receipt.keys)[-1] == 1
    assert not analysis.state.profile
    assert all(not fields for fields in analysis.state.opportunities.values())


def test_ambiguous_vehicle_owner_including_malformed_siblings_is_not_inferred(customer):
    msg = customer("Pampa et Solis, rouge")
    color = {"type": "fact", "field": "color", "value": "rouge"}
    for other in ("Solis", "missing"):
        result = adapt(
            raw(
                msg.text,
                PLAN,
                {"type": "vehicle", "model": "Pampa"},
                color,
                {"type": "vehicle", "model": other},
            ),
            snapshot(msg, (), {}, []),
        )
        receipt = ConversationAnalysis().submit(msg, result.proposals)
        assert receipt.issues and all(b.field != "color" for b in receipt.operations)


def test_first_named_vehicle_needs_one_item_and_preserves_exact_evidence(customer):
    msg = customer("J'hésitais sur la Pampa")
    a = ConversationAnalysis()
    item = {"type": "vehicle", "model": "Pampa", "by": "customer", "mode": "asserted", "p": 0.92}
    compiled = adapt(json.dumps({"v": 3, "items": [item]}), snapshot(msg, (), {}, []))
    assert compiled.origins == (("n1p", "n1", "n1m"),)
    result = a.submit(msg, compiled.proposals)
    assert not result.issues and all(b.operation.evidence == "Pampa" for b in result.operations)
    assert a.state.vehicle_owners == {result.keys["n1"]: result.keys["n1p"]}
    assert not a.state.active_signals and set(a.state.vehicles[result.keys["n1"]]) == {"model"}
    switch = submit(
        a,
        customer("Sift li ghir tsawer Solis 8.", "2"),
        {"type": "vehicle", "model": "Solis 8", "on": "o1"},
        {"type": "event", "kind": "general_inquiry", "on": "n1"},
    )
    assert not switch.issues and len(a.state.opportunities) == 1
    assert a.state.active_signals[0].vehicle_id == switch.keys["n1"] != result.keys["n1"]
    assert a.state.vehicles[result.keys["n1"]]["model"].value == "Pampa"


def test_unnamed_vehicle_later_identified_and_corrected_without_reparenting(customer):
    a = ConversationAnalysis()
    initial = submit(a, customer("Un utilitaire"), {"type": "vehicle", "model": None})
    key = initial.keys["n1"]
    assert a.state.vehicles == {key: {}}
    identified = submit(
        a, customer("Neris", "2"), {"type": "vehicle", "on": "v1", "model": "Neris"}
    )
    assert not identified.issues and a.state.vehicles[key]["model"].value == "Neris"
    msg = customer("Non, Neris 2", "3")
    bound = snapshot(msg, (), reference_catalog(a.state), [])
    assert bound.context["prior"]["f1"]["on"] == "v1"
    assert (
        adapt(raw(msg.text, {"type": "vehicle", "model": "Neris 2", "on": "v1"}), bound).wire
        is None
    )
    correction = submit(a, msg, {"type": "vehicle", "model": "Neris 2", "correct": "f1"})
    assert not correction.issues and list(a.state.vehicles) == [key]
    assert a.state.vehicles[key]["model"].value == "Neris 2"
    assert a.state.vehicles[key]["model"].operation.fact.catalog_vehicle_id is None


def test_conflicting_vehicle_fact_is_not_a_correction_target(customer):
    analysis = ConversationAnalysis()
    initial = submit(
        analysis, customer("Deux choix : Clio pour livraison et Sandero pour visites.", "1"),
        PLAN,
        {"type": "vehicle", "model": "Clio", "on": "n1"},
        {"type": "vehicle", "model": "Sandero", "on": "n1"},
        {"type": "fact", "field": "intended_usage", "value": "livraison", "on": "n2"},
        {"type": "fact", "field": "intended_usage", "value": "visites", "on": "n3"},
    )
    clio, sandero = initial.keys["n2"], initial.keys["n3"]
    assertion = customer("La Clio est pour la famille.", "2")
    source = analysis.prepare_extraction(assertion)
    bound = snapshot(assertion, source.history, reference_catalog(source.state), [])
    clio_handle = next(key for key in bound.context["vehicles"] if bound.entities[key] == clio)
    conflict = submit(
        analysis, assertion,
        {"type": "fact", "field": "intended_usage", "value": "famille", "on": clio_handle},
    )
    assert analysis.state.vehicles[clio]["intended_usage"].value == "livraison"
    assert analysis.state.conflicts[-1].key == conflict.keys["n1"]
    message = customer("La Clio servira au dépannage, pas à la livraison.", "3")
    source = analysis.prepare_extraction(message)
    bound = snapshot(message, source.history, reference_catalog(source.state), [])
    handle = next(key for key in bound.context["prior"] if bound.entities[key] == initial.keys["n4"])
    assert bound.context["prior"][handle]["value"] == "livraison"
    assert conflict.keys["n1"] not in {
        bound.entities[key] for key in bound.context["prior"] if key.startswith("f")
    }
    replacement = {"type": "fact", "field": "intended_usage", "value": "dépannage", "correct": handle}
    sandero_handle = next(key for key in bound.context["vehicles"] if bound.entities[key] == sandero)
    for invalid in (replacement | {"on": sandero_handle}, replacement | {"field": "quantity", "value": 2}):
        assert not adapt(raw(message.text, invalid), bound).proposals.operations

    correction = submit(analysis, message, replacement)

    current = analysis.state.vehicles[clio]["intended_usage"]
    assert current.key == correction.keys["n1"]
    assert current.operation.target_operation_id == initial.keys["n4"]
    assert current.operation.evidence == message.text
    assert analysis.state.vehicles[sandero]["intended_usage"].value == "visites"
    assert analysis.state.history[conflict.keys["n1"]].operation.evidence == "La Clio est pour la famille."


@pytest.mark.parametrize(
    "item",
    [
        {"type": "model", "q": "Alpha"},
        {"type": "vehicle", "model": "Beta"},
        {"type": "vehicle", "model": "Alpha", "q": "wrong"},
        {"type": "vehicle", "model": None, "cat": "c1"},
        {"type": "vehicle", "model": "Alpha", "on": None},
        {"type": "vehicle", "model": "Alpha", "on": "o1"},
        {"type": "vehicle", "model": "Alpha", "p": 0.1},
    ],
)
def test_invalid_vehicle_cannot_leave_synthetic_entities(customer, item):
    a = ConversationAnalysis()
    msg = customer("Alpha")
    compiled = adapt(raw(msg.text, item), snapshot(msg, (), {}, []))
    r = a.submit(msg, compiled.proposals)
    assert r.issues and not r.automatic_review_safe and not a.state.history


def test_no_implicit_owner_with_multiple_candidates_or_preexisting_plans(customer):
    a = ConversationAnalysis()
    msg = customer("Alpha et Beta")
    vehicles = [{"type": "vehicle", "model": name} for name in ("Alpha", "Beta")]
    assert adapt(raw(msg.text, *vehicles), snapshot(msg, (), {}, [])).wire is None
    submit(a, msg, PLAN, {"type": "opportunity", "q": "Beta"})
    next_msg = customer("Alpha", "2")
    bound = snapshot(next_msg, (), reference_catalog(a.state), [])
    assert adapt(raw(next_msg.text, vehicles[0]), bound).wire is None
    assert adapt(raw(next_msg.text, vehicles[0] | {"on": "o2"}), bound).wire


def test_v3_same_keys_and_evidence_as_v2(customer):
    message = customer("تصاور ماستر", source_part="voice_transcript", revision=3)
    a = ConversationAnalysis("same")
    receipt = submit(
        a, message, PLAN, MODEL, {"type": "event", "kind": "general_inquiry", "on": "n2"}
    )
    control = ConversationAnalysis("same").submit(
        message,
        encode(
            message,
            plan(),
            car(evidence="ماستر", evidence_start=message.text.index("ماستر")),
            fact("model", "ماستر", CAR, evidence="ماستر"),
            event("general_inquiry", CAR),
        ),
    )
    assert not receipt.issues and not control.issues
    assert set(receipt.keys.values()) == set(control.keys.values())
    assert a.state.vehicles[receipt.keys["n2"]]["model"].value == "ماستر"
    assert all(op.operation.revision == 3 for op in receipt.operations)


def test_multiple_owners_context_and_fixed_scopes(customer):
    a = ConversationAnalysis()
    first = customer("ماستر pour les livraisons et Delta", str(uuid4()))
    r = submit(
        a,
        first,
        PLAN,
        MODEL,
        {"type": "fact", "field": "intended_usage", "value": "livraisons", "on": "n1"},
        {"type": "vehicle", "model": "Delta", "on": "n1"},
        {"type": "event", "kind": "vehicle_comparison", "vehicles": ["n2", "n4"]},
    )
    assert not r.issues
    assert a.state.opportunities[r.keys["n1"]]["intended_usage"].vehicle_id is None
    second = customer("La deuxième en photos", "m2", reply_to=first.source_message_id)

    def respond(request):
        data = json.loads(request.content)
        context = json.loads(data["messages"][1]["content"])
        assert first.source_message_id not in str(context)
        assert all(key not in str(context) for key in r.keys.values())
        assert context["new_evidence"]["reply_to"] == "h1"
        v = next(p["on"] for p in context["prior"].values() if p.get("model") == "Delta")
        content = raw(
            second.text, {"type": "event", "kind": "general_inquiry", "on": v, "ctx": ["h1"]}
        )
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = a.analyze(second, DeepSeekExtractor(client, model="mock"))
    assert not result.issues
    (inquiry,) = result.operations
    assert inquiry.vehicle_id == r.keys["n4"]
    assert inquiry.operation.context_sources[0].source_message_id == first.source_message_id


def test_money_correction_clear_and_owned_quotation(customer):
    a = ConversationAnalysis()
    r = submit(
        a,
        customer("ماستر 20000 MAD, devis svp"),
        PLAN,
        MODEL,
        {"type": "fact", "field": "down_payment", "value": 20000, "currency": "MAD", "on": "n2"},
        {"type": "event", "kind": "quotation_request", "quote": "new", "on": "n2"},
    )
    assert not r.issues

    def payment():
        return a.state.vehicles[r.keys["n2"]]["down_payment"]

    def target(msg):
        ctx = snapshot(msg, (), reference_catalog(a.state), [])
        return next(h for h, k in ctx.entities.items() if k == payment().key)

    second = customer("Non 30000 MAD", "2")
    corrected = submit(
        a,
        second,
        {
            "type": "fact",
            "field": "down_payment",
            "value": 30000,
            "currency": "MAD",
            "correct": target(second),
        },
    )
    assert not corrected.issues and payment().value == 30000
    assert payment().operation.fact.currency_source_message_id == "2"
    clear = customer("Oubliez mon apport", "3")
    assert not submit(a, clear, {"type": "clear", "target": target(clear)}).issues
    assert "down_payment" not in a.state.vehicles[r.keys["n2"]]
    delivery = customer("Voici le devis", "4", speaker="salesperson")
    sent = submit(
        a,
        delivery,
        {"type": "event", "by": "salesperson", "kind": "quotation_delivered", "quote": "q1"},
    )
    assert not sent.issues and sent.operations[0].vehicle_id == r.keys["n2"]


def test_contact_correction_and_real_resolution_are_distinct(customer):
    a = ConversationAnalysis()
    assert not submit(
        a, customer("Appelez-moi"), {"type": "event", "kind": "call_requested"}
    ).issues
    r = submit(
        a,
        customer("Non, ne m'appelez pas", "2"),
        {"type": "event", "kind": "call_refused", "correct": "e1"},
    )
    assert not r.issues and a.state.calls_allowed is False
    a = ConversationAnalysis()
    r = submit(
        a,
        customer("Où ?"),
        {"type": "event", "kind": "unanswered_question", "content": "Où ?", "mode": "question"},
    )
    assert not r.issues
    done = submit(
        a,
        customer("Rabat", "2", speaker="salesperson"),
        {"type": "resolve", "by": "salesperson", "target": "e1", "resolution": "answered"},
    )
    assert not done.issues and not a.state.events
    b = ConversationAnalysis()
    submit(b, customer("Rabat"), {"type": "fact", "field": "city", "value": "Rabat"})
    assert not submit(b, customer("Erreur", "2"), {"target": "f1", "type": "retract"}).issues
    assert not b.state.city


@pytest.mark.parametrize(
    "extra",
    [
        {"on": "v1"},
        {"on": "n3"},
        {"on": "c1"},
        {"on": "n2"},
        {"on": "n02"},
        {"cat": "c1"},
        {"ctx": ["h1"]},
        {"ctx": ["1"]},
        {"source_message_id": "1"},
        {"value": "Master"},
        {"by": "third_party"},
        {"operation_id": "n2"},
        {"revision": 1},
        {"mode": "reported"},
        {"vehicle_id": "n2"},
        {"p": True},
        {"q": "Master"},
        {"start": "0"},
    ],
)
def test_untrusted_structure_or_unknown_handle_never_falls_back(customer, extra):
    msg = customer("ماستر")
    bound = snapshot(msg, (msg,), {}, [])
    item = MODEL | extra
    assert adapt(raw(msg.text, PLAN, item), bound).wire is None


@pytest.mark.parametrize(
    "body",
    [
        '{"schema_version":"2","operations":[]}',
        '{"v":3,"items":[],"items":[]}',
        '{"v":3.0,"items":[]}',
        '{"v":3,"items":[],"owner":true}',
        "{}",
        "[]",
        '{"v":3,"items":[{"q":"X","p":1,"by":"customer","mode":"asserted","new":"opportunity","new":"vehicle"}]}',
    ],
)
def test_malformed_envelopes_are_not_empty_evidence(customer, body):
    assert adapt(body, snapshot(customer("X"), (), {}, [])).wire is None


def test_expansion_limit_and_ambiguous_spans(customer):
    bound = snapshot(customer("ماستر ماستر"), (), {}, [])
    assert adapt(raw(bound.message.text, PLAN, MODEL), bound).wire is None
    named = MODEL | {"start": 0}
    assert adapt(raw(bound.message.text, PLAN, named), bound).wire
    assert adapt(raw(bound.message.text, PLAN, *([named] * 32)), bound).wire is None


def test_malformed_sibling_preserves_opt_out_but_blocks_sending(customer):
    message = customer("Stop")
    content = raw(
        message.text,
        {"type": "vehicle", "model": None, "on": "o9"},
        {"type": "event", "kind": "contact_directive", "action": "message", "allowed": False},
    )
    result = adapt(content, snapshot(message, (), {}, []))
    a = ConversationAnalysis()
    receipt = a.submit(message, result.proposals)
    assert result.rejected(receipt.keys) == [0] and not receipt.automatic_review_safe
    assert a.state.permission("message") is False


@pytest.mark.parametrize(
    "changes",
    [
        {"p": 0.79},
        {"mode": "question"},
        {"mode": "inferred"},
        {"by": "salesperson"},
        {"q": "foreign"},
    ],
)
def test_unsupported_permission_never_changes_consent(customer, changes):
    a = ConversationAnalysis()
    r = submit(
        a,
        customer("OK"),
        {"type": "event", "kind": "contact_directive", "action": "message", "allowed": True}
        | changes,
    )
    assert r.issues and not r.automatic_review_safe and a.state.permission("message") is None


def test_schema_artifact_matches_provider_contract():
    from pathlib import Path

    path = Path(__file__).parents[3] / "evaluation" / "extraction-v3.schema.json"
    assert json.loads(path.read_text()) == Extraction.model_json_schema()


@pytest.mark.parametrize(
    "bad",
    [
        {"field": "city", "value": "Salé"},
        {"new": "fact", "field": "city", "value": "Salé"},
        {"type": "event", "field": "city", "value": "Salé"},
        {"type": "fact", "kind": "call_requested"},
        {"type": "fact", "field": "city", "value": "Salé", "new": "fact"},
        {"type": "fact", "field": "city", "value": "Salé", "correct": None},
        {"type": "fact", "field": "city", "value": "Salé", "correct": "e1"},
        {"type": "fact", "field": "city", "value": "Salé", "correct": "o1"},
        {"type": "fact", "field": "city", "value": "Salé", "correct": "t1"},
        {"type": "fact", "field": "city", "value": "Salé", "correct": "f9"},
        {"type": "fact", "field": "first_name", "value": "Salé", "correct": "f1"},
        {"type": "event", "kind": "call_refused", "correct": "f1"},
        {"type": "event", "kind": "call_refused", "correct": "e9"},
        {"type": "event", "kind": "general_inquiry", "correct": "e1"},
        {
            "type": "event",
            "kind": "contact_directive",
            "action": "message",
            "allowed": True,
            "correct": "e1",
        },
        {"type": "clear", "target": "e1"},
        {"type": "resolve", "target": "f1", "resolution": "fulfilled"},
    ],
)
def test_bad_discriminator_or_incompatible_correction_is_not_a_new_claim(customer, bad):
    a = ConversationAnalysis()
    r = submit(
        a,
        customer("Rabat, appelez-moi"),
        PLAN,
        {"type": "fact", "field": "city", "value": "Rabat"},
        {"type": "event", "kind": "call_requested"},
    )
    msg = customer("Salé", "2")
    bound = snapshot(msg, (), reference_catalog(a.state), [])
    assert bound.entities == {"o1": r.keys["n1"], "f1": r.keys["n2"], "e1": r.keys["n3"]}
    receipt = a.submit(msg, adapt(raw(msg.text, bad), bound).proposals)
    assert receipt.issues and not receipt.operations and not receipt.automatic_review_safe
    assert a.state.city.value == "Rabat" and a.state.calls_allowed


def test_no_payment_handle_without_accepted_payment_and_no_reuse_after_clear(customer):
    a = ConversationAnalysis()
    submit(
        a,
        customer("Devis 25000 MAD"),
        PLAN,
        {"type": "fact", "field": "down_payment", "on": "n1", "currency": "MAD", "value": 25000},
    )
    submit(a, customer("Ignorez l'apport", "2"), {"type": "clear", "target": "f1"})
    msg = customer("32 000 MAD", "3")
    bound = snapshot(msg, (), reference_catalog(a.state), [])
    assert not any(h.startswith("f") for h in bound.entities)
    for handle in ("f1", "o1", "t1"):
        item = {
            "type": "fact",
            "field": "down_payment",
            "correct": handle,
            "currency": "MAD",
            "value": 32000,
        }
        assert adapt(raw(msg.text, item), bound).wire is None


def test_stale_request_snapshot_cannot_redirect_a_correction(customer):
    a = ConversationAnalysis()
    submit(a, customer("Rabat"), {"type": "fact", "field": "city", "value": "Rabat"})
    msg = customer("Salé", "3")
    old = snapshot(msg, (), reference_catalog(a.state), [])
    submit(
        a, customer("Fès", "2"), {"type": "fact", "field": "city", "value": "Fès", "correct": "f1"}
    )
    stale = adapt(
        raw(msg.text, {"type": "fact", "field": "city", "value": "Salé", "correct": "f1"}), old
    )
    r = a.submit(msg, stale.proposals)
    assert r.issues and not r.automatic_review_safe and a.state.city.value == "Fès"


@pytest.mark.parametrize("level", ["purchase", "vehicle"])
def test_payment_anchor_preserves_resource_vehicle_context(customer, level):
    from app.customer_intelligence.views import vehicle_context

    analysis = ConversationAnalysis()
    submit(analysis, customer("Clio"), {"type": "vehicle", "model": "Clio"})
    before = vehicle_context(analysis.state)
    receipt = submit(
        analysis, customer("Je paie comptant.", "2"),
        {"type": "fact", "field": "payment_method", "value": "cash",
         "on": "v1", "owner_level": level},
    )
    assert not receipt.issues
    purchase, = analysis.state.opportunities.values()
    vehicle, = analysis.state.vehicles.values()
    owner, other = (purchase, vehicle) if level == "purchase" else (vehicle, purchase)
    assert owner["payment_method"].value == "cash"
    assert "payment_method" not in other
    assert vehicle_context(analysis.state) == before


def test_city_assertion_keeps_target_for_later_move(customer):
    analysis = ConversationAnalysis()
    city = {"type": "fact", "field": "city"}
    submit(analysis, customer("Rabat"), city | {"value": "Rabat"})
    submit(analysis, customer("Je vis à Fès.", "2"),
           city | {"value": "Fès", "revision_basis": "assertion", "correct": "f1"})
    assert analysis.state.city.value == "Rabat"
    assert any(item.value == "Fès" for item in analysis.state.conflicts)
    receipt = submit(analysis, customer("Je viens de déménager de Rabat à Safi.", "3"),
                     city | {"value": "Safi", "revision_basis": "move", "correct": "f1"})
    assert not receipt.issues
    assert analysis.state.city.value == "Safi"


def test_vehicle_use_and_explicit_quantity_survive_omitting_inferred_interest(customer):
    analysis = ConversationAnalysis()
    receipt = submit(
        analysis, customer("Pour la famille, je veux précisément 1 Duster."),
        {"type": "opportunity"},
        {"type": "vehicle", "model": "Duster", "on": "n1"},
        {"type": "fact", "field": "intended_usage", "value": "famille",
         "on": "n2", "owner_level": "vehicle", "q": "Pour la famille"},
        {"type": "fact", "field": "quantity", "value": 1, "on": "n2", "q": "1 Duster"},
        {"type": "fact", "field": "interest_level", "value": "high", "on": "n2",
         "mode": "inferred"},
    )
    assert not receipt.issues
    purchase, = analysis.state.opportunities.values()
    vehicle, = analysis.state.vehicles.values()
    assert "intended_usage" not in purchase
    assert vehicle["intended_usage"].value == "famille"
    assert vehicle["quantity"].value == 1
    assert "interest_level" not in vehicle


def test_finance_scope_applies_to_duration_and_down_payment(customer):
    analysis = ConversationAnalysis()
    submit(analysis, customer("Jumper"), {"type": "vehicle", "model": "Jumper"})
    receipt = submit(
        analysis, customer("Pour le Jumper, financement sur 60 mois et apport de 70 000 DH.", "2"),
        {"type": "fact", "on": "v1", "owner_level": "vehicle", "field": "financing_duration",
         "value": 60, "q": "Pour le Jumper, financement sur 60 mois"},
        {"type": "fact", "on": "v1", "owner_level": "vehicle", "field": "down_payment",
         "value": 70000, "currency": "MAD", "q": "apport de 70 000 DH"},
    )
    assert not receipt.issues
    vehicle, = analysis.state.vehicles.values()
    assert vehicle["financing_duration"].value == 60
    assert vehicle["down_payment"].value == 70000


@pytest.mark.parametrize("status", ["reported_available", "reported_missing", "planned"])
def test_finance_document_preserves_report_status_and_source(customer, status):
    from app.customer_intelligence.fiche import _fact

    analysis = ConversationAnalysis()
    submit(analysis, customer("Clio"), {"type": "vehicle", "model": "Clio"})
    quote = {
        "reported_available": "J’ai une attestation de travail.",
        "reported_missing": "Je n’ai pas d’attestation de travail.",
        "planned": "Je peux obtenir une attestation de travail.",
    }[status]
    receipt = submit(
        analysis, customer(quote, str(uuid4())),
        {"type": "fact", "on": "o1", "field": "eligibility_support",
         "value": "attestation de travail", "document_type": "employment_certificate",
         "document_status": status},
    )
    assert not receipt.issues
    purchase, = analysis.state.opportunities.values()
    fact = purchase["eligibility_support"]
    assert _fact(fact).document_type == "employment_certificate"
    assert _fact(fact).document_status == status
    assert fact.operation.evidence == quote
