"""Regrade the frozen typed-V3 pairs offline. No provider or application writes."""

import argparse
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import UUID

from app.customer_intelligence.contract import _unique_object
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.v3 import adapt
from app.customer_intelligence.v3_context import snapshot
from app.customer_intelligence.views import reference_catalog
from app.resource_library.schemas import CatalogVehicle
from evaluation.equivalence import SCORING_VERSION, reviewed_checks
from evaluation.thinking import CASES, MODES, REVIEW, check, digest, sample_wire


def historical_wire(raw: str) -> str:
    """Only rename fields. Never repair old missing owners, targets or duplicated declarations."""
    doc = json.loads(raw, object_pairs_hook=_unique_object)
    for item in doc["items"]:
        if item["type"] == "model" and "on" in item:
            item["type"] = "vehicle"
            item["model"] = item.pop("q")
        elif item["type"] == "vehicle":
            item["model"] = None
    return json.dumps(doc, ensure_ascii=False)


def review(path: Path):
    fixtures = json.loads(CASES.read_text())
    annotations = json.loads(REVIEW.read_text())
    *rows, summary = map(json.loads, path.read_text().splitlines())
    recorded = {(r["case"], r["turn"], r["mode"]): r for r in rows}
    if (
        summary["fixture_hash"] != digest(fixtures)
        or len(recorded) != len(rows)
        or len(rows) != len(MODES) * sum(len(c["turns"]) for c in fixtures)
    ):
        raise ValueError("Expected the original complete paired recording")
    for fixture in fixtures:
        name = fixture["name"]
        prefix = ConversationAnalysis(name)
        vehicles = [
            {
                "id": str(UUID(int=i)),
                "make": label.split(" ", 1)[0],
                "model": label.split(" ", 1)[1],
            }
            for i, label in enumerate(fixture["catalog"], 1)
        ]
        catalog = {UUID(v["id"]): CatalogVehicle.model_validate(v) for v in vehicles}
        for n, turn in enumerate(fixture["turns"], 1):
            msg = Message(
                source_message_id=str(n),
                source_part="voice_transcript" if turn.get("voice") else "text",
                revision=1,
                speaker="customer",
                text=turn["text"],
            )
            source = prefix.prepare_extraction(msg)
            bound = snapshot(msg, source.history, reference_catalog(source.state), vehicles)
            labels = annotations.get(f"{name}/{n}", {}).get("labels", {})
            expected = dict(turn["expected"])
            if "models" in expected:
                expected["catalog_id"] = vehicles[turn.get("catalog_index", 0)]["id"]
            for mode in MODES:
                row = recorded[name, n, mode]
                if row["expected"] != expected or row["pair"] != digest([row["request"], expected]):
                    raise ValueError("Changed expectation or request")
                analysis = deepcopy(prefix)
                compiled = adapt(historical_wire(row["raw"]), bound)
                receipt = analysis.submit(msg, compiled.proposals, catalog=catalog)
                state = analysis.state
                strict = check(expected, source.state, receipt, state)
                if (
                    strict != row["checks"]
                    or list(receipt.issues) != row["issues"]
                    or all(strict.values()) != row["semantic"]
                ):
                    raise ValueError(f"Original grade did not reproduce: {name}/{n}/{mode}")
                reviewed = reviewed_checks(strict, labels, source.state, receipt, state)
                yield {
                    "case": name,
                    "turn": n,
                    "mode": mode,
                    "pair": row["pair"],
                    "original": row["semantic"],
                    "reviewed": all(reviewed.values()),
                    "original_correction": row["correction"],
                    "reviewed_correction": reviewed["correction"]
                    if labels.get("refusal_span")
                    else row["correction"],
                    "checks": reviewed,
                    "issues": receipt.issues,
                    "scoring_version": SCORING_VERSION,
                }
            # Both modes received the same gold prefix, never the preceding prediction.
            wire = historical_wire(sample_wire(turn, turn["sample"]))
            if prefix.submit(msg, adapt(wire, bound).proposals, catalog=catalog).issues:
                raise ValueError("Invalid original prefix")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = list(review(args.recording))
    with open(args.output, "x", opener=lambda p, f: os.open(p, f, 0o600)) as output:
        for row in rows:
            print(json.dumps(row), file=output)
    for mode in MODES:
        arm = [r for r in rows if r["mode"] == mode]
        print(
            mode,
            {
                k: sum(bool(r[k]) for r in arm)
                for k in ("original", "reviewed", "original_correction", "reviewed_correction")
            },
        )


if __name__ == "__main__":
    main()
