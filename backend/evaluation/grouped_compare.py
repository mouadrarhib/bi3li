"""Paired flat/grouped V3 retests. Freeze both prompts offline before live use."""

import argparse
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import httpx

from app.core.config import DeepSeekSettings
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.v3_grouped import GroupedExtractor, schema_valid
from app.resource_library.schemas import CatalogVehicle
from evaluation.grouped_samples import grouped_sample
from evaluation.meter import Budget, BudgetStop
from evaluation.reliability import limit
from evaluation.scenarios import Case, Turn
from evaluation.thinking import CASES, REVIEW, digest, sample_wire, summary, trial
from evaluation.transport import EvaluationTransport

ARMS = ("flat", "grouped")
ATLAS = {
    "name": "atlas-switch",
    "catalog": ["Atlas Noria 3", "Atlas Noria 5"],
    "turns": [
        {
            "text": "Je regardais la Noria 3 avant.",
            "expected": {"models": ["Noria 3"]},
            "sample": [{"type": "vehicle", "model": "Noria 3", "cat": "c1"}],
        },
        {
            "text": "Daba bghit tsawer dyal Noria 5, 3afak.",
            "catalog_index": 1,
            "expected": {
                "models": ["Noria 5"],
                "events": ["general_inquiry"],
                "vehicle": "Noria 5",
                "retain": "Noria 3",
            },
            "sample": [
                {"type": "vehicle", "model": "Noria 5", "cat": "c2", "on": "o1"},
                {"type": "event", "kind": "general_inquiry", "on": "n1"},
            ],
        },
    ],
}


def run_arm(prefix, source, case, expected, flat, arm, budget, guard, live=None, headers=None):
    grouped = arm == "grouped"
    options = {"extractor": GroupedExtractor, "validate": schema_valid} if grouped else {}
    row, analysis = trial(
        prefix,
        source,
        case,
        expected,
        "enabled",
        grouped_sample(flat) if grouped else flat,
        budget,
        live,
        headers or {},
        guard,
        **options,
    )
    if "checks" in row:
        state = analysis.state
        checks = row["checks"]
        checks["single_plan"] = len(state.opportunities) == 1
        checks["vehicle_count"] = len(state.vehicles) == (2 if "retain" in expected else 1)
        if "down_payment" in expected:
            checks["payment_scope"] = all("down_payment" not in v for v in state.vehicles.values())
            checks["currency"] = any(
                "down_payment" in v and v["down_payment"].operation.fact.currency == "MAD"
                for v in state.opportunities.values()
            )
            if "correct" in expected:
                checks["inquiry_scope"] = any(
                    b.kind == "financing_inquiry"
                    and b.vehicle_id is None
                    and b.opportunity_id in state.opportunities
                    for b in state.events.values()
                )
                row["correction"] = (
                    row["correction"] and checks["currency"] and checks["payment_scope"]
                )
        if "retain" in expected:
            checks["original_vehicle"] = all(
                state.vehicles.get(k) == v for k, v in source.state.vehicles.items()
            )
        row["semantic"] = all(checks.values())
    return row, analysis


def prepare():
    """Materialize all contexts and verify both fixture encodings without a transport."""
    cases = [c for c in json.loads(CASES.read_text()) if c["name"] in {"apport", "switch"}]
    reviews = json.loads(REVIEW.read_text())
    plans = []
    for fixture in [*cases, ATLAS]:
        case = Case(fixture["name"], tuple(Turn(t["text"]) for t in fixture["turns"]))
        prefix = ConversationAnalysis(case.name)
        vehicles = tuple(
            CatalogVehicle(id=UUID(int=i), make=n.split(" ", 1)[0], model=n.split(" ", 1)[1])
            for i, n in enumerate(fixture["catalog"], 1)
        )
        for number, turn in enumerate(fixture["turns"], 1):
            msg = Message(
                source_message_id=str(number),
                speaker="customer",
                revision=1,
                text=turn["text"],
                source_part="voice_transcript" if turn.get("voice") else "text",
            )
            source = replace(prefix.prepare_extraction(msg), vehicle_catalog=vehicles)
            expected = turn["expected"].copy()
            if "models" in expected:
                expected["catalog_id"] = str(vehicles[turn.get("catalog_index", 0)].id)
            sample = reviews.get(f"{case.name}/{number}", turn)["sample"]
            args = (prefix, source, case, expected, sample_wire(turn, sample))
            requests = {}
            for arm in ARMS:
                guard = {}
                control, after = run_arm(*args, arm, Budget(0), guard)
                if not all(control[k] for k in ("schema", "accepted", "semantic")):
                    raise ValueError(f"Bad fixture {case.name}/{number}/{arm}: {control}")
                requests[arm] = guard["request"]
                if arm == "flat":
                    next_prefix = after
            if requests["flat"]["messages"][1:] != requests["grouped"]["messages"][1:]:
                raise ValueError("Different user contexts")
            spec = {
                "case": case.name,
                "turn": number,
                "expected": expected,
                "constraints": {
                    "plans": 1,
                    "vehicles": 2 if "retain" in expected else 1,
                    "preserve_prior_vehicle": "retain" in expected,
                    "payment_currency": "MAD" if "down_payment" in expected else None,
                    "financing_owner": "opportunity" if "down_payment" in expected else None,
                },
                "requests": requests,
                "source_part": msg.source_part,
                "thinking": "enabled",
                "order": list(ARMS if len(plans) % 2 == 0 else ARMS[::-1]),
            }
            plans.append((spec, args))
            prefix = next_prefix
    if len(plans) != 6:
        raise ValueError("Incomplete comparison suite")
    return plans


def compare(plans, budget, live=None, headers=None):
    for spec, args in plans:
        if live is not None:
            probe = Budget(budget.limit, budget.spent)
            for payload in spec["requests"].values():
                body = payload | {"thinking": {"type": "enabled"}}
                probe.reserve(
                    len(httpx.Request("POST", "https://api.deepseek.com", json=body).content),
                    body["max_tokens"],
                )
        for arm in spec["order"]:
            guard = {"request": spec["requests"][arm], "reserved": True}
            row, _ = run_arm(*args, arm, budget, guard, live, headers)
            yield dict(
                case=spec["case"],
                turn=spec["turn"],
                arm=arm,
                pair=digest(spec),
                origin="retest" if live else "fixture",
                attempt=1,
                **row,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-usd", type=limit)
    args = parser.parse_args()
    if args.live != bool(args.max_usd):
        parser.error("Only authorized live comparisons require a shared --max-usd")
    plans = prepare()
    manifest = [spec for spec, _ in plans]
    headers = {}

    def private(path, flags):
        return os.open(path, flags, 0o600)

    if args.live:
        if json.loads(args.frozen.read_text()) != manifest:
            parser.error("Frozen requests or expectations changed")
        settings = DeepSeekSettings()
        if settings.model != "deepseek-flash" or settings.extraction_version != 3:
            parser.error("Only deepseek-flash V3 is supported")
        headers["Authorization"] = "Bearer " + settings.api_key.get_secret_value()
    else:
        with open(args.frozen, "x", opener=private) as fp:
            json.dump(manifest, fp, ensure_ascii=False, indent=2)
    budget = Budget(args.max_usd or 0)
    rows = []
    with (
        open(args.output, "x", opener=private) as out,
        EvaluationTransport() if args.live else nullcontext() as live,
    ):
        stopped = False
        try:
            for row in compare(plans, budget, live, headers):
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                rows.append(row)
        except BudgetStop:
            stopped = True
        report = {
            "summary": summary(rows, ARMS, "arm"),
            "manifest": digest(manifest),
            "budget_stop": stopped,
            "completed_pairs": len(rows) // 2,
            "spent_or_reserved_usd": budget.spent / 1e9,
        }
        print(json.dumps(report), file=out)
        print(json.dumps(report, indent=2))
    return int(
        stopped or any(not all(r[k] for k in ("schema", "semantic", "accepted")) for r in rows)
    )


if __name__ == "__main__":
    raise SystemExit(main())
