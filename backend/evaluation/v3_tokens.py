"""Offline content-token comparison for the two original Flash reference tapes."""

import argparse
import json
from collections import Counter
from pathlib import Path

from app.customer_intelligence.provider import _CATALOG_GUIDANCE, PROMPT
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.v3 import adapt
from app.customer_intelligence.v3_context import Snapshot, snapshot
from app.customer_intelligence.v3_grouped import GROUPED_PROMPT, adapt_grouped
from app.customer_intelligence.v3_prompt import V3_PROMPT
from evaluation.grouped_samples import grouped_sample


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def reconstruct(raw: str, source: Snapshot) -> str:
    """Only the four operation types observed in the clean reference captures."""
    handles = {key: h for h, key in source.entities.items() if h[0] in "ovc"}
    aliases = {}
    items = []

    def ref(value):
        return aliases[value["local"]] if isinstance(value, dict) else handles[value]

    operations = json.loads(raw)["operations"]
    named = {
        op["fact"]["vehicle_id"]["local"]: op
        for op in operations
        if op.get("fact", {}).get("field") == "model" and isinstance(op["fact"]["vehicle_id"], dict)
    }
    for op in operations:
        if op in named.values():
            continue
        item = {
            "q": op["evidence"],
            "p": op["confidence_score"],
            "by": op["subject"],
            "mode": "inferred" if op["basis"] == "inferred" else op["modality"],
        }
        if op.get("context_sources"):
            item["ctx"] = [
                next(h for h, src in source.history.items() if src == citation)
                for citation in op["context_sources"]
            ]
        match op["operation"]:
            case "create_opportunity":
                item["type"] = "opportunity"
            case "create_vehicle":
                item.update(type="vehicle", model=None, on=ref(op["opportunity_id"]))
                if mention := named.get(op["operation_id"]):
                    model = mention["fact"]
                    if model["value"] not in mention["evidence"]:
                        raise ValueError("Not a literal mention")
                    item["model"] = model["value"]
                    del item["q"]
                    if "catalog_vehicle_id" in model:
                        item["cat"] = handles[model["catalog_vehicle_id"]]
            case "set_fact" | "record_event":
                item["type"] = "fact" if "fact" in op else "event"
                data = dict(op.get("fact") or op["event"])
                owner = data.pop("opportunity_id", None)
                anchor = data.pop("vehicle_id", owner)
                if "vehicle_ids" in data:
                    item["vehicles"] = [ref(v) for v in data.pop("vehicle_ids")]
                elif anchor:
                    item["on"] = ref(anchor)
                if data.get("field") == "model":
                    item["type"] = "vehicle"
                    data.pop("field")
                    del item["q"]
                    item["model"] = data.pop("value")
                    if item["model"] not in op["evidence"]:
                        raise ValueError("Not a literal mention")
                    if "catalog_vehicle_id" in data:
                        item["cat"] = handles[data.pop("catalog_vehicle_id")]
                item.update(data)
            case _:
                raise ValueError("Unexpected reference operation")
        items.append(item)
        aliases[op["operation_id"]] = f"n{len(items)}"
    # Keep explicit opportunity scope in this conservative size comparison.
    result = compact({"v": 3, "items": items})
    wire = adapt(result, source).wire
    if not wire or len(json.loads(wire)["operations"]) != len(operations):
        raise ValueError("Invalid V3 reconstruction")
    return result


def main() -> None:
    from tokenizers import Tokenizer

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("tapes", type=Path, nargs="+")
    args = parser.parse_args()
    tokenizer = Tokenizer.from_file(str(args.tokenizer))
    if hasattr(tokenizer, "compile"):
        tokenizer = tokenizer.compile()

    def tokens(text):
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    totals = Counter()
    for tape in args.tapes:
        for row in map(json.loads, tape.read_text().splitlines()):
            if "name" not in row:
                continue
            totals["conversations"] += 1
            calls = (c for c in row["calls"] if c["phase"] == "extraction")
            for call, review in zip(calls, row["reviews"], strict=True):
                data = call["context"]
                vehicles = data.get("vehicle_catalog", [])
                bound = snapshot(
                    Message.model_validate(data["new_evidence"]),
                    tuple(Message.model_validate(m) for m in data["historical_context"]),
                    data.get("reference_catalog", {}),
                    vehicles,
                )
                totals["inputs"] += 1
                totals["v2_input"] += tokens(
                    PROMPT + (_CATALOG_GUIDANCE if vehicles else "")
                ) + tokens(compact(data))
                totals["v3_input"] += tokens(V3_PROMPT) + tokens(compact(bound.context))
                totals["grouped_input"] += tokens(GROUPED_PROMPT) + tokens(compact(bound.context))
                if review["issues"]:
                    continue
                raw = call["raw_json"]
                totals["outputs"] += 1
                totals["v2_raw"] += tokens(raw)
                totals["v2_compact"] += tokens(compact(json.loads(raw)))
                flat = reconstruct(raw, bound)
                grouped = grouped_sample(flat)
                original = adapt(flat, bound)
                candidate = adapt_grouped(grouped, bound)
                if not candidate.wire:
                    raise ValueError("Invalid grouped reconstruction")

                def operations(wire):
                    return sorted(
                        compact({k: v for k, v in op.items() if k != "operation_id"})
                        for op in json.loads(wire)["operations"]
                    )

                if operations(original.wire) != operations(candidate.wire):
                    raise ValueError("Grouped reconstruction changed operation payloads")
                totals["v3_compact"] += tokens(flat)
                totals["grouped_compact"] += tokens(grouped)
    print(json.dumps(totals, indent=2))


if __name__ == "__main__":
    main()
