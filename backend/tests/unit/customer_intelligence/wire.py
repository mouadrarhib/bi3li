"""Hand-authored V2 wire inputs. No state, schema or evaluation helpers."""

import json

PLAN = {"opportunity_id": {"local": "plan"}}
CAR = {**PLAN, "vehicle_id": {"local": "car"}}
NEW_QUOTE = {"quotation_id": {"create": "quotation"}}


def encode(message, *items, **extra):
    source = {
        "source_message_id": message.source_message_id,
        "source_part": message.source_part,
        "revision": message.revision,
        "evidence": message.text,
        "subject": message.speaker,
        "modality": "asserted",
        "basis": "confirmed",
        "confidence_score": 0.97,
    }
    return json.dumps(
        {
            "schema_version": "2",
            "operations": [
                {**source, "operation_id": f"op{i}", **item} for i, item in enumerate(items)
            ],
            **extra,
        },
        ensure_ascii=False,
    )


def plan(**changes):
    return {
        "operation": "create_opportunity",
        "operation_id": "plan",
        "evidence_start": 0,
        **changes,
    }


def car(parent=PLAN, **changes):
    return {
        "operation": "create_vehicle",
        "operation_id": "car",
        **parent,
        "evidence_start": 0,
        **changes,
    }


def fact(field, value, scope=None, **changes):
    return {
        "operation": "set_fact",
        "fact": {"field": field, "value": value, **(scope or {})},
        **changes,
    }


def mad(mid):
    return {"currency": "MAD", "currency_source_message_id": str(mid)}


def event(kind, scope=None, **changes):
    return {"operation": "record_event", "event": {"kind": kind, **(scope or {})}, **changes}
