"""Evaluate synthetic conversations through PostgreSQL and simulated WhatsApp."""

import argparse
import json
import os
from contextlib import nullcontext
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from sqlalchemy.orm import sessionmaker

from app.core.config import DeepSeekSettings
from app.customer_intelligence.provider import DeepSeekExtractor
from app.customer_intelligence.v3_grouped import GroupedExtractor
from app.whatsapp.media import MediaStorage
from evaluation.compare import configure_postgres, isolated_postgres
from evaluation.completeness import COMPLETENESS_HOLDOUT, COMPLETENESS_REGRESSION
from evaluation.meter import Budget, BudgetStop, Exchange
from evaluation.scenarios import INJECTED, PREVIOUS, REGRESSION, UNSEEN, Case
from evaluation.scorecard import expected, grade, summary
from evaluation.transport import EvaluationTransport
from evaluation.workflow import exercise


def limit(value: str) -> int:
    try:
        amount = Decimal(value)
        if amount.is_finite() and Decimal("0.000000001") <= amount <= 1000:
            return int(amount * 10**9)
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError("Supply a positive USD cap (maximum 1000).")


def specification(case: Case) -> dict:
    return json.loads(json.dumps({"scenario": asdict(case), "expected": expected(case)}))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--attempt", choices=["first", "retest"])
    parser.add_argument(
        "--raw-control",
        action="store_true",
        help="Replay only: measure the same responses without local reference normalization",
    )
    parser.add_argument("--max-usd", type=limit, default="0.05")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--suite",
        choices=[
            "all", "regression", "unseen", "previous", "gallery", "reply", "safety",
            "completeness", "completeness-unseen",
        ],
        default="all",
    )
    parser.add_argument("--case", action="append")
    parser.add_argument("--provider", choices=["meta", "gowa"], default="meta")
    parser.add_argument("--grouped", action="store_true", help="Offline grouped V3 fixtures only")
    args = parser.parse_args()
    if args.grouped and not args.offline:
        parser.error("--grouped requires --offline")
    if args.live != bool(args.attempt):
        parser.error("Specify --attempt first or --attempt retest only with --live.")
    if args.raw_control and not args.replay:
        parser.error("--raw-control requires an offline recording")
    if args.offline and args.suite == "completeness-unseen":
        parser.error("The completeness holdout has no reconstructed replies; use live or replay.")
    if args.grouped and args.suite == "completeness":
        parser.error("The completeness baseline uses flat V3.")
    cases = [
        c
        for c in (*REGRESSION, *UNSEEN, *PREVIOUS)
        if args.suite == "all"
        or (args.suite == "unseen" and c in UNSEEN)
        or (args.suite == "previous" and c in PREVIOUS)
        or (c in REGRESSION and args.suite in ("regression", c.suite))
    ]
    if args.suite == "completeness":
        cases = list(COMPLETENESS_REGRESSION)
    elif args.suite == "completeness-unseen":
        cases = list(COMPLETENESS_HOLDOUT)
    tapes = {}
    origin = "reconstructed"
    if args.replay:
        records = [json.loads(line) for line in args.replay.read_text().splitlines()]
        tapes = {row["name"]: row for row in records if "name" in row}
        if not tapes or len(tapes) != len(records) - 1 or "summary" not in records[-1]:
            parser.error("Expected a complete report with unique case names.")
        if not args.case and args.suite == "all":
            args.case = list(tapes)
        origin = "replay"
    headers = {}
    if args.live:
        cases = [c for c in cases if c.fault not in INJECTED]
        settings = DeepSeekSettings()
        if settings.model != "deepseek-flash":
            parser.error("The price schedule only covers deepseek-flash.")
        headers = {"Authorization": "Bearer " + settings.api_key.get_secret_value()}
        origin = "captured"
    if args.case:
        cases = [c for c in cases if c.name in args.case]
        if {c.name for c in cases} != set(args.case):
            parser.error("Unknown or unavailable case for this suite/mode.")
    if not cases:
        parser.error("Empty suite")
    if args.provider == "gowa" and any(c.fault == "partial" for c in cases):
        parser.error("Select cases other than Meta-only 'partial'; GoWA HTTP faults are ambiguous.")
    if args.replay:
        for case in cases:
            tape = tapes.get(case.name, {})
            if any(tape.get(k) != v for k, v in specification(case).items()):
                parser.error(f"Missing or changed scenario: {case.name}")
    configure_postgres()
    budget = Budget(args.max_usd)
    rows = []
    stopped = False
    with (
        open(
            args.output, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
        ) as output,
        isolated_postgres() as (engine, _),
        TemporaryDirectory(prefix="bi3li-media-") as directory,
        EvaluationTransport() if args.live else nullcontext() as live,
        patch(
            "app.customer_intelligence.evidence.normalize_local_references",
            lambda op, declarations, catalog: (op, ()),
        )
        if args.raw_control
        else nullcontext(),
    ):
        sessions = sessionmaker(bind=engine)
        for case in cases:
            tape = tapes.get(case.name)
            row = dict(
                name=case.name,
                split="unseen"
                if case in UNSEEN
                else "previous"
                if case in PREVIOUS
                else "completeness-unseen"
                if case in COMPLETENESS_HOLDOUT
                else "completeness"
                if case in COMPLETENESS_REGRESSION
                else "regression",
                raw_control=args.raw_control,
                whatsapp_provider=args.provider,
                origin=origin,
                attempt=args.attempt,
                **specification(case),
                calls=[],
                timings={},
                uploads=[],
                dispatch=[],
                passed=False,
            )
            if tape:
                row.update(replayed_origin=tape["origin"], replayed_attempt=tape["attempt"])
            exchange = Exchange(case, budget, live, tape["calls"] if tape else None, row["calls"])
            if args.grouped:
                exchange.grouped = True
                row["variant"] = "grouped"
            exchange.truncated = bool(tape and tape.get("root_cause") == "budget")
            started = perf_counter()
            try:
                exercise(
                    sessions,
                    MediaStorage(Path(directory)),
                    exchange,
                    headers,
                    row,
                    extractor=GroupedExtractor if args.grouped else DeepSeekExtractor,
                    whatsapp_provider=args.provider,
                )
                if tape and len(row["calls"]) != len(tape["calls"]):
                    raise ValueError("Recording length mismatch")
                grade(case, row)
            except BudgetStop:
                row.update(root_cause="budget", problems=["stopped before next request"])
                stopped = True
            except Exception as error:  # noqa: BLE001 - sanitize at the CLI boundary and fail closed
                # Never copy upstream exceptions, credentials, SQL parameters or headers.
                row.update(root_cause="worker", problems=[type(error).__name__])
                stopped = True
            row["seconds"] = perf_counter() - started
            row["estimated_usd"] = sum(c["estimated_usd"] for c in row["calls"])
            output.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            output.flush()
            print(case.name, "PASS" if row["passed"] else row["problems"])
            rows.append(row)
            if stopped:
                break
        totals = summary(rows, len(cases))
        totals.update(
            origin=origin,
            attempt=args.attempt,
            charged_estimate_usd=budget.spent / 1e9,
            cap_usd=budget.limit / 1e9,
            simulated_whatsapp=True,
        )
        totals["raw_control"] = args.raw_control
        for split, group in (
            ("unseen", UNSEEN),
            ("regression", REGRESSION),
            ("previous", PREVIOUS),
            ("completeness", COMPLETENESS_REGRESSION),
            ("completeness-unseen", COMPLETENESS_HOLDOUT),
        ):
            split_cases = [c for c in cases if c in group]
            if split_cases:
                totals[split] = summary([r for r in rows if r["split"] == split], len(split_cases))
        totals["not_run"] = [case.name for case in cases[len(rows) :]]
        if args.suite == "completeness-unseen":
            hits, _ = totals["semantic_exact"]
            totals["completeness_target_met"] = (
                hits * 100 >= 95 * len(COMPLETENESS_HOLDOUT)
                and not totals["not_run"]
                and not totals["unauthorized_dispatches"]
            ) if args.live and args.attempt == "first" and not args.case else None
        totals["unseen_target_met"] = None
        if args.live and args.attempt == "first" and set(UNSEEN) <= set(cases) and not stopped:
            metrics = totals["unseen"]
            totals["unseen_target_met"] = (
                all(
                    n > 0 and hits * 100 >= 95 * n
                    for hits, n in (metrics["eligible_success"], metrics["resource_selection"])
                )
                and not totals["unauthorized_dispatches"]
                and not totals["duplicates"]
                and not totals["unapproved_copy_cases"]
                and not totals.get("regression", {}).get("failures")
            )
        output.write(json.dumps({"summary": totals}) + "\n")
        print(json.dumps(totals, indent=2))
    return int(stopped or bool(totals["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
