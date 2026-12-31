import json

import pytest

from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.v3 import adapt
from app.customer_intelligence.v3_context import snapshot
from app.customer_intelligence.v3_grouped import adapt_grouped, schema_valid
from app.customer_intelligence.views import reference_catalog


def claim(category, q, **fields):
    return dict(type=category, q=q, by="customer", mode="asserted", p=0.97, **fields)


def car(name, *items, **fields):
    return claim("vehicle", name, model=name, items=list(items), **fields)


def encode(*items):
    return json.dumps({"v": 3, "items": items}, ensure_ascii=False)


def submit(a, msg, *items):
    source = a.prepare_extraction(msg)
    bound = snapshot(msg, source.history, reference_catalog(source.state), [])
    raw = encode(*items)
    compiled = adapt_grouped(raw, bound)
    receipt = a.submit(msg, compiled.proposals)
    return receipt, compiled


def payment(value, **fields):
    return claim(
        "fact", f"{value} MAD", field="down_payment", value=value, currency="MAD", **fields
    )


def test_same_field_different_owners_and_correction(customer):
    a = ConversationAnalysis()
    m = customer("Silène 25000 MAD ou Véga 10000 MAD")
    plan = claim(
        "opportunity", m.text, items=[car("Silène"), payment(25000), car("Véga", payment(10000))]
    )
    assert not adapt(encode(plan), snapshot(m, (), {}, [])).wire
    r, c = submit(a, m, plan)
    assert not r.issues and not c.rejected(r.keys)
    assert c.paths[-1] == "/items/0/items/2/items/0"
    owner, second = r.keys["n1"], r.keys["n4"]
    assert a.state.opportunities[owner]["down_payment"].value == 25000
    assert "down_payment" not in a.state.vehicles[r.keys["n2"]]
    prior = a.state.vehicles[second]["down_payment"]
    msg = customer("Non 15000 MAD", "2")
    ctx = snapshot(msg, (), reference_catalog(a.state), [])
    target = next(h for h, k in ctx.entities.items() if k == prior.key)
    r, _ = submit(a, msg, payment(15000, correct=target))
    assert not r.issues and a.state.vehicles[second]["down_payment"].value == 15000
    assert a.state.opportunities[owner]["down_payment"].value == 25000


def test_explicit_comparison_subset_and_mixed_prior(customer):
    a = ConversationAnalysis()
    m = customer("Palma, je compare Dune et Lune")
    comparison = claim(
        "event",
        "je compare Dune et Lune",
        kind="vehicle_comparison",
        vehicles=[car("Dune"), car("Lune")],
    )
    r, c = submit(a, m, claim("opportunity", m.text, items=[car("Palma"), comparison]))
    assert not r.issues and len(a.state.vehicles) == 3
    assert c.paths[2] == "/items/0/items/1/vehicles/0"
    assert next(b for b in r.operations if b.kind).compared == (r.keys["n3"], r.keys["n4"])
    msg = customer("Comparer avec Alta", "2")
    ctx = snapshot(msg, (), reference_catalog(a.state), [])
    result, _ = submit(
        a,
        msg,
        claim("event", msg.text, kind="vehicle_comparison", on="o1", vehicles=["v1", car("Alta")]),
    )
    assert not result.issues
    assert next(b for b in result.operations if b.kind).compared == (
        ctx.entities["v1"],
        result.keys["n1"],
    )


def test_nested_and_prior_quotes(customer):
    a = ConversationAnalysis()
    msg = customer("Dune devis puis annulation")
    request = claim(
        "event",
        "devis",
        kind="quotation_request",
        quote="new",
        items=[claim("event", "annulation", kind="quotation_withdrawn")],
    )
    r, _ = submit(a, msg, car("Dune", request))
    assert not r.issues
    quote = a.state.quotations[r.keys["n2"]]
    assert quote.status == "withdrawn" and quote.request.scope == quote.resolution.scope
    b = ConversationAnalysis()
    request.pop("items")
    r, _ = submit(b, msg, car("Dune", request))
    delivered = claim("event", "Voici", kind="quotation_delivered", quote="q1") | {
        "by": "salesperson"
    }
    receipt, _ = submit(b, customer("Voici", "2", speaker="salesperson"), delivered)
    assert not receipt.issues and receipt.operations[0].vehicle_id == r.keys["n1"]


@pytest.mark.parametrize(
    "bad",
    [
        claim("event", "Stop", kind="general_inquiry", on="n1"),
        claim("event", "Stop", kind="quotation_withdrawn", quote="n1"),
        claim("event", "Stop", kind="vehicle_comparison", vehicles=["n1", "n2"]),
        car("Stop", on="n1"),
        car("Stop", claim("event", "Stop", kind="general_inquiry", on="o1")),
        car("Stop", claim("fact", "Stop", field="purchase_motivation", value="Stop")),
        car("Stop", claim("fact", "Stop", field="color", value="Stop", correct="f1")),
        car("Stop", car("Stop")),
        car("Stop", claim("event", "Stop", kind="call_requested")),
        claim("opportunity", "Stop", items=[claim("fact", "Stop", field="color", value="Stop")]),
    ],
)
def test_quarantine_preserves_independent_consent(customer, bad):
    a = ConversationAnalysis()
    stop = claim("event", "Stop", kind="contact_directive", action="message", allowed=False)
    assert not schema_valid(encode(bad, stop))
    r, c = submit(a, customer("Stop"), bad, stop)
    assert r.issues and c.rejected(r.keys) and not r.automatic_review_safe
    assert a.state.permission("message") is False
    assert not any(b.kind and b.kind != "contact_directive" for b in r.operations)


def test_invalid_parent_cannot_promote_children_or_bind_unknown_handles(customer):
    for parent in (
        car("Missing", payment(10000)),
        car("Dune", payment(10000), on="o9"),
        car("Dune", payment(10000)) | {"p": 0.1},
    ):
        a = ConversationAnalysis()
        receipt, _ = submit(a, customer("Dune 10000 MAD"), parent)
        assert receipt.issues and not a.state.history


def test_nested_size_and_duplicate_key_limits(customer):
    bound = snapshot(customer("Dune"), (), {}, [])
    many = claim("event", "Dune", kind="general_inquiry")
    for raw in (
        encode(car("Dune", *([many] * 63))),
        '{"v":3,"items":[],"items":[]}',
        encode(car("Dune")).replace('"model":', '"model":"Other","model":'),
    ):
        result = adapt_grouped(raw, bound)
        assert result.proposals.issues and not result.proposals.operations


def test_unnamed_vehicle_later_named_then_switched(customer):
    a = ConversationAnalysis()
    first, _ = submit(a, customer("un utilitaire"), claim("vehicle", "un utilitaire", model=None))
    old = first.keys["n1"]
    named, _ = submit(a, customer("Pampa", "2"), claim("vehicle", "Pampa", model="Pampa", on="v1"))
    assert not named.issues and a.state.vehicles[old]["model"].value == "Pampa"
    msg = customer("Photos Solis 8", "3")
    r, _ = submit(a, msg, car("Solis 8", claim("event", msg.text, kind="general_inquiry"), on="o1"))
    assert not r.issues and len(a.state.vehicles) == 2
    assert a.state.active_signals[0].vehicle_id == r.keys["n1"] != old


def test_two_plans_cannot_be_joined_through_comparison(customer):
    a = ConversationAnalysis()
    m = customer("Palma, Dune")
    first, _ = submit(
        a, m, *(claim("opportunity", name, items=[car(name)]) for name in ("Palma", "Dune"))
    )
    assert not first.issues and len(set(a.state.vehicle_owners.values())) == 2
    msg = customer("Comparer", "2")
    r, _ = submit(
        a, msg, claim("event", msg.text, kind="vehicle_comparison", vehicles=["v1", "v2"])
    )
    assert r.issues and not r.operations and not r.automatic_review_safe


def test_consent_transition_needs_current_compatible_event(customer):
    a = ConversationAnalysis()
    r, _ = submit(a, customer("Appelez"), claim("event", "Appelez", kind="call_requested"))
    assert not r.issues and a.state.calls_allowed is True
    bad, _ = submit(
        a,
        customer("Pas de SMS", "2"),
        claim(
            "event",
            "Pas de SMS",
            kind="contact_directive",
            action="message",
            allowed=False,
            correct="e1",
        ),
    )
    assert bad.issues and a.state.calls_allowed is True
    r, _ = submit(a, customer("Non", "3"), claim("event", "Non", kind="call_refused", correct="e1"))
    assert not r.issues and a.state.calls_allowed is False


def test_prior_fact_correction_cannot_change_owner_or_field(customer):
    a = ConversationAnalysis()
    msg = customer("Dune 25000 MAD")
    first, _ = submit(a, msg, car("Dune", payment(25000)))
    msg = customer("Non 32000 MAD", "2")
    prior = snapshot(msg, (), reference_catalog(a.state), [])
    handle = next(k for k, v in prior.entities.items() if v == first.keys["n2"])
    for change in ({"field": "budget_min"}, {"on": "o1"}, {"correct": "f99"}):
        bad = payment(32000, correct=handle) | change
        assert adapt_grouped(encode(bad), prior).wire is None
    r, _ = submit(a, msg, claim("clear", msg.text, target=handle))
    assert not r.issues and "down_payment" not in a.state.vehicles[first.keys["n1"]]
