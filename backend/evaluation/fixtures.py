"""4.17 annotations translated into the atomic contract, independently of state checks."""

import json

from app.customer_intelligence.schemas import Message
from evaluation.corpus import Turn

# The old rubric did not label these speech acts separately from the resulting state.
_ADDITIONAL_EVENTS = {
    ("quote-delivered", 3): "quotation_delivered",
    ("second-vehicle", 3): "quotation_withdrawn",
    ("voice-revision", 2): "quotation_withdrawn",
}


def source(index: int, turn: Turn, previous: dict[str, Message]) -> Message:
    mid = str(turn.revises or index)
    return Message(
        source_message_id=mid,
        source_part="voice_transcript" if turn.voice else "text",
        revision=previous[mid].revision + 1 if turn.revises else 1,
        speaker=turn.speaker,
        text=turn.text,
        reply_to=str(turn.replies_to) if turn.replies_to else None,
    )


def citation(message: Message) -> dict:
    return {
        "source_message_id": message.source_message_id,
        "source_part": message.source_part,
        "revision": message.revision,
        "evidence": message.text,
    }


def labels(case: str, index: int, turn: Turn, message: Message) -> tuple[list[dict], list[dict]]:
    facts = []
    events = set()
    cite = citation(message)
    for label in turn.labels:
        kind, *parts = label.split(":")
        if kind == "v":
            brand, model, *attributes = parts
            facts.append({**cite, "field": "model", "value": model})
            facts.append({**cite, "field": "brand", "value": brand, "vehicle": model})
            if attributes:
                key, value = attributes
                facts.append({**cite, "field": key, "value": value, "vehicle": model})
        elif kind in ("p", "o"):
            field, value = parts
            if field in ("budget_max", "monthly_payment", "financing_duration", "has_trade_in"):
                value = json.loads(value)
            facts.append({**cite, "field": field, "value": value})
        elif kind == "s":
            events.add(parts[0])
        elif kind == "d":
            events.add("call_requested" if parts[1] == "true" else "call_refused")
        elif kind == "a" and parts[0] == "call":
            events.add("call_requested")
        elif label != "a:quotation":
            raise ValueError(f"Unmapped annotation: {label}")
    if (case, index) in _ADDITIONAL_EVENTS:
        events.add(_ADDITIONAL_EVENTS[case, index])
    return facts, [{**cite, "kind": k} for k in sorted(events)]


def annotated(case: str, index: int, turn: Turn, message: Message, first: dict[str, str]) -> str:
    """Explicit V2 bindings for the single-plan development fixtures; never read expected checks."""
    facts, events = labels(case, index, turn, message)
    operations = []

    def add(alias, operation, **payload):
        operations.append(
            {
                **citation(message),
                "operation_id": alias,
                "operation": operation,
                "subject": message.speaker,
                "modality": "asserted",
                "basis": "confirmed",
                "confidence_score": 1.0,
                **payload,
            }
        )

    purchase = any(f["field"] != "city" for f in facts) or any(
        e["kind"] not in {"call_requested", "call_refused"} for e in events
    )
    if purchase and index == 1:
        add("plan", "create_opportunity", evidence_start=0)
    plan = {"opportunity_id": first["plan"] if purchase and index != 1 else {"local": "plan"}}
    vehicle = {**plan, "vehicle_id": {"local": "vehicle"}}
    new_vehicle = any(f["field"] == "model" for f in facts)
    if new_vehicle:
        add("vehicle", "create_vehicle", evidence_start=0, **plan)
    for item in facts:
        name = item["field"]
        scope = plan
        if name == "city":
            scope = {}
        elif "vehicle" in item or name == "model" or case == "monthly-currency":
            scope = vehicle
        if name in {"monthly_payment", "budget_max"}:
            scope = {
                **scope,
                "currency": "MAD",
                "currency_source_message_id": message.source_message_id,
            }
        fact = {**scope, "field": name, "value": item["value"]}
        if (case, index, name) == ("city-correction", 2, "city"):
            add(name, "correct_fact", fact=fact, target_operation_id=first["city"])
        else:
            add(name, "set_fact", fact=fact)
    for item in events:
        kind = item["kind"]
        scope = plan
        if kind in {"call_requested", "call_refused"}:
            scope = {}
        elif kind == "quotation_request":
            scope = {**vehicle, "quotation_id": {"create": "quotation"}}
        elif kind in {"quotation_withdrawn", "quotation_delivered"}:
            scope = {
                **plan,
                "vehicle_id": first["vehicle"],
                "quotation_id": first["quotation_request"],
            }
        elif new_vehicle and case != "loan-blocker":
            scope = vehicle
        add(kind, "record_event", event={"kind": kind, **scope})
    return json.dumps({"schema_version": "2", "operations": operations})


def with_faults(raw: str, message: Message) -> str:
    """Corrupt the completion without changing the underlying conversation."""
    data = json.loads(raw)
    cite = {
        **citation(message),
        "operation": "record_event",
        "subject": "customer",
        "basis": "confirmed",
        "modality": "asserted",
        "confidence_score": 1.0,
    }
    faults = [
        {"event": {"kind": "call_requested"}, "source_message_id": "history"},
        {"event": {"kind": "call_refused"}, "revision": message.revision + 1},
        {"event": {"kind": "call_requested"}, "evidence": "missing excerpt"},
        {"event": {"kind": "ready_to_purchase", "opportunity_id": "unknown"}},
        {
            "event": {
                "kind": "quotation_request",
                "opportunity_id": "unknown",
                "quotation_id": "unknown",
            }
        },
        {"event": {"kind": "call_requested"}, "subject": "third_party"},
        {"event": {"kind": "call_requested"}, "modality": "hypothetical"},
        {"operation": "set_fact", "fact": {"field": "city", "value": "Rabat"}, "revision": 99},
        {"operation": "set_fact", "fact": {"field": "budget_max", "value": 17000}},
        {"operation": "set_fact", "fact": {"field": "has_trade_in", "value": True}},
        {"operation": "decide", "lead_score": 100, "drafts": ["call"], "summary": "Approved"},
    ]
    data["operations"].extend(
        {**cite, "operation_id": f"fault{i}", **fault} for i, fault in enumerate(faults)
    )
    return json.dumps(data)
