"""Parse individual proposals. No provider output is itself accepted evidence."""

import json
from collections import Counter
from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from app.customer_intelligence.schemas import MAX_OPERATIONS, Message, Operation

MAX_COMPLETION_BYTES = 64 * 1024
_OPERATION = TypeAdapter(Operation)


@dataclass(frozen=True)
class Proposals:
    operations: tuple[Operation, ...] = ()
    issues: tuple[str, ...] = ()
    referenced: frozenset[str] = frozenset()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key.")
    return result


def _local_targets(item: dict) -> set[str]:
    """Remember intended links even when a malformed child cannot be parsed."""
    targets = set()
    for payload in (item, item.get("fact"), item.get("event")):
        if not isinstance(payload, dict):
            continue
        refs = [payload.get("opportunity_id"), payload.get("vehicle_id")]
        if isinstance(payload.get("vehicle_ids"), list):
            refs.extend(payload["vehicle_ids"])
        for ref in refs:
            if isinstance(ref, dict) and isinstance(ref.get("local"), str):
                targets.add(ref["local"])
    return targets


def _locate_declaration(item: dict, text: str) -> str | None:
    """Fill only omitted offsets. Explicit V2 spans still require normal source binding."""
    if (
        item.get("operation") not in ("create_opportunity", "create_vehicle")
        or "evidence_start" in item
    ):
        return None
    quote = item.get("evidence")
    if not isinstance(quote, str) or not quote or (start := text.find(quote)) < 0:
        return "missing_evidence"
    # A second occurrence may overlap the first.
    if text.find(quote, start + 1) >= 0:
        return "ambiguous_evidence"
    item["evidence_start"] = start
    return None


def parse_output(raw: str, message: Message | None = None) -> Proposals:
    try:
        if not isinstance(raw, str) or len(raw.encode()) > MAX_COMPLETION_BYTES:
            return Proposals(issues=("invalid_output",))
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return Proposals(issues=("invalid_json",))
    if (
        not isinstance(data, dict)
        or data.keys() != {"schema_version", "operations"}
        or data["schema_version"] != "2"
        or not isinstance(data["operations"], list)
        or len(data["operations"]) > MAX_OPERATIONS
    ):
        return Proposals(issues=("invalid_v2_envelope",))
    # Quarantine malformed siblings and every ambiguous alias, including forward references.
    items = data["operations"]
    counts = Counter(
        item["operation_id"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("operation_id"), str)
    )
    referenced = frozenset(
        alias for item in items if isinstance(item, dict) for alias in _local_targets(item)
    )
    valid, issues = [], []
    for index, item in enumerate(items):
        if (
            message is not None
            and isinstance(item, dict)
            and (issue := _locate_declaration(item, message.text))
        ):
            issues.append(f"operations[{index}]:{issue}")
            continue
        try:
            op = _OPERATION.validate_json(json.dumps(item, allow_nan=False))
        except (ValidationError, ValueError, RecursionError):
            issues.append(f"operations[{index}]:invalid_shape")
            continue
        if counts[op.operation_id] != 1 or getattr(op, "target_operation_id", None) in counts:
            issues.append(f"operations[{index}]:ambiguous_reference")
            continue
        valid.append(op)
    return Proposals(tuple(valid), tuple(issues), referenced)
