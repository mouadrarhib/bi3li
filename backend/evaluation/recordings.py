"""Read local completions only. Never use a trace's stored scores, labels or snapshots."""

import json
from pathlib import Path
from typing import get_args

from app.customer_intelligence.provider import ExtractionError, completion_content
from app.customer_intelligence.schemas import FactField, Message
from evaluation.corpus import DEVELOPMENT
from evaluation.fixtures import citation


def load(path: Path) -> dict[tuple[str, int], dict]:
    rows = {}
    with path.open("rb") as stream:
        for line in stream:
            if len(line) > 2_000_000:
                raise ValueError("Recording row too large.")
            row = json.loads(line)
            case, turn = row["case"], row["turn"]
            if (
                case not in DEVELOPMENT
                or type(turn) is not int
                or not 1 <= turn <= len(DEVELOPMENT[case])
            ):
                raise ValueError("Unknown fixture.")
            if (case, turn) in rows:
                raise ValueError("Duplicate turn.")
            if sum(key in row for key in ("output", "response", "calls")) != 1:
                raise ValueError("Expected exactly one completion source.")
            if "fixture" in row and row["fixture"] != DEVELOPMENT[case][turn - 1].text:
                raise ValueError("Source mismatch.")
            rows[case, turn] = row
    expected = {(case, i) for case, _ in rows for i in range(1, len(DEVELOPMENT[case]) + 1)}
    if not rows or rows.keys() != expected:
        raise ValueError("Supply whole conversations.")
    return rows


def _json(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def recorded_output(row: dict, history: dict[str, Message]) -> str:
    if "output" in row:
        return _json(row["output"])
    try:
        if "response" in row:
            return completion_content(_json(row["response"]))
        if not row["calls"]:  # Historical router skipped the turn.
            return '{"facts":[],"events":[]}'
        call = row["calls"][-1]
        raw = (
            completion_content(call["raw_response_body"])
            if call.get("raw_response_body")
            else call["raw_completion"]
        )
        return _legacy(json.loads(raw), row["source_aliases"], history)
    except (ExtractionError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return ""  # Count a malformed completion, never substitute the gold one.


def _legacy(data: dict, aliases: dict, history: dict[str, Message]) -> str:
    """4.17 used numeric citations, not spans. Expand only the cited fixture turn."""
    facts, events = [], []

    def cite(alias: object, part: str | None = None) -> dict:
        if type(alias) is not int:
            return {}
        message = history.get(str(aliases.get(str(alias))))
        if not message:
            return {}
        source = citation(message)
        if part is not None:
            source["source_part"] = part
        return source

    def fields(values: dict, alias: int | None = None) -> None:
        model = values.get("model")
        if isinstance(model, dict):
            model = model.get("value")
        for name, item in values.items():
            if name not in get_args(FactField):
                continue
            if isinstance(item, dict):
                source = cite(item.get("source_message_id"), item.get("source_part"))
                value = item.get("value")
            else:
                source, value = cite(alias), item
            if name in ("brand", "transmission", "fuel_type"):
                source["vehicle"] = model
            facts.append({**source, "field": name, "value": value})

    def directive(item: dict, source: dict) -> None:
        if item.get("action") == "call" and type(item.get("allowed")) is bool:
            events.append(
                {**source, "kind": "call_requested" if item["allowed"] else "call_refused"}
            )

    if "events" in data:
        for event in data["events"]:
            alias = event.get("id")
            source = cite(alias, event.get("part"))
            if event["event"] in ("profile", "purchase", "vehicle"):
                fields(event["fields"], alias)
            elif event["event"] == "signal":
                events.append({**source, "kind": event["kind"]})
            elif event["event"] == "consent":
                directive(event, source)
    elif "i" in data:
        kind = {"c": "call_requested", "p": "pricing_request", "q": "quotation_request"}.get(
            data["i"]
        )
        if kind:
            events.append({**cite(1), "kind": kind})
    elif "conversation_summary" in data:
        fields(data.get("customer_profile", {}))
        for plan in data.get("sales_opportunities", []):
            fields(plan)
            for vehicle in plan.get("vehicle_interests", []):
                fields(vehicle)
            for signal in plan.get("qualification_signals", []):
                source = cite(signal.get("source_message_id"), signal.get("source_part"))
                events.append({**source, "kind": signal["kind"]})
        for item in data["conversation_summary"].get("contact_directives", []):
            directive(item, cite(item.get("source_message_id")))
    else:
        raise ValueError("Unknown recording contract.")
    return json.dumps({"facts": facts, "events": events})
