"""Run the isolated Client Fiche reliability suite (flat V3, extraction only)."""

import argparse
import hashlib
import json
import os
from contextlib import nullcontext
from dataclasses import asdict, is_dataclass
from functools import partial
from pathlib import Path
from time import perf_counter

from sqlalchemy.orm import sessionmaker

from app.core.config import DeepSeekSettings
from evaluation.compare import configure_postgres, isolated_postgres
from evaluation.fiche_cases import HOLDOUT, OFFLINE, SALES_HOLDOUT, VERSION
from evaluation.fiche_fixtures import reconstruct
from evaluation.fiche_score import expectation, metrics
from evaluation.fiche_workflow import exercise, grade
from evaluation.meter import Budget, BudgetStop, Exchange
from evaluation.reliability import limit
from evaluation.transport import EvaluationTransport


def _encode(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda item: asdict(item) if is_dataclass(item) else str(item),
    )


def summarize(cases, rows: list[dict], budget: Budget) -> dict:
    by_case = {row["name"]: row for row in rows}
    calls = [call for row in rows for call in row["calls"]]
    turns = [turn for row in rows for turn in row.get("turns", [])]
    total_turns = sum(len(case.turns) for case in cases)
    total_worker = sum(
        getattr(turn, "speaker", "customer") == "customer" for case in cases for turn in case.turns
    )
    extracted, projected, corrections = [], [], []
    for case in cases:
        result = by_case.get(case.name, {})
        expected, final = expectation(case, protected_city=result.get("origin") == "reconstructed")
        extracted.append((expected, result.get("extracted", [])))
        projected.append((final, result.get("final", [])))
        corrections.append(
            (
                [mark for mark in expected if mark.qualifier.startswith("correct:")],
                [
                    mark
                    for mark in result.get("extracted", [])
                    if mark.qualifier.startswith("correct:")
                ],
            )
        )
    scores = {
        key: [sum(bool(turn.get(key)) for turn in turns), total_turns]
        for key in ("raw_json_valid", "v3_compliant", "accepted", "persisted", "one_call")
    }
    passed = sum(row["passed"] for row in rows)
    expected_history = sum(
        bool(item.disputed or item.corrects) for case in cases for item in case.expected
    )
    return {
        **scores,
        "independent_worker": [sum(bool(turn.get("job_done")) for turn in turns), total_worker],
        "api_checkpoints_exact": [
            sum(step["exact"] for row in rows for step in row.get("checkpoints", [])),
            total_turns,
        ],
        "api_checkpoints_reviewed_wording": [
            sum(step["reviewed_wording_exact"] for row in rows for step in row.get("checkpoints", [])),
            total_turns,
        ],
        "final_fields_reviewed_wording": [
            sum(len(row["reviewed_final_differences"]["matched"]) for row in rows),
            sum(len(expected) for expected, _ in projected),
        ],
        "final_api_exact": [
            sum(
                len(row.get("checkpoints", [])) == len(case.turns)
                and row["checkpoints"][-1]["exact"]
                for case in cases
                if (row := by_case.get(case.name))
            ),
            len(cases),
        ],
        "history_checks": [
            sum(row["history_checks"][0] for row in rows),
            expected_history,
        ],
        "cases_passed": [passed, len(cases)],
        "exact_case_target_met": passed * 100 >= len(cases) * 95,
        "not_run": [case.name for case in cases if case.name not in by_case],
        "extraction": metrics(extracted),
        "final_api": metrics(projected),
        "corrections": metrics(corrections),
        "provider_calls": [len(calls), total_turns],
        "calls_with_usage": sum(bool(call["usage"]) for call in calls),
        "tokens": {
            name: sum(counts)
            if (counts := [call["usage"][name] for call in calls if name in call["usage"]])
            else None
            for name in (
                "prompt_tokens",
                "completion_tokens",
                "reasoning_tokens",
                "total_tokens",
                "prompt_cache_hit_tokens",
                "prompt_cache_miss_tokens",
            )
        },
        "latency_seconds": {
            "sum_provider": sum(call["seconds"] for call in calls),
            "mean_provider": sum(call["seconds"] for call in calls) / len(calls) if calls else None,
            "max_provider": max((call["seconds"] for call in calls), default=None),
            "sum_workflow": sum(row["seconds"] for row in rows),
        },
        "estimated_usd": budget.spent / 1e9,
        "cap_usd": budget.limit / 1e9 if budget.limit else None,
        "full_reservation_sample_usd": sum(
            (call["request_bytes"] + 2048) * 300 + call["max_tokens"] * 1200 for call in calls
        )
        / 1e9,
    }


def _replay_tapes(
    path: Path, cases, frozen: dict, digest: str, attempt: str
) -> dict[str, list[dict]]:
    manifest, *rows, totals = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    if (
        manifest.get("origin") != "captured"
        or manifest.get("attempt") != attempt
        or manifest.get("frozen") != frozen
        or manifest.get("sha256") != digest
        or totals.get("summary", {}).get("provider_calls")
        != [sum(len(case.turns) for case in cases)] * 2
        or [row.get("name") for row in rows] != [case.name for case in cases]
    ):
        raise ValueError("Expected a complete original Client Fiche holdout capture.")
    tapes = {}
    for case, row in zip(cases, rows, strict=True):
        calls = row["calls"]
        if (
            len(calls) != len(case.turns)
            or row.get("origin") != "captured"
            or row.get("attempt") != attempt
        ):
            raise ValueError("Incomplete or changed recorded case.")
        tapes[case.name] = calls
    return tapes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--replay", type=Path, help="Replay a complete original holdout capture")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--attempt", choices=("first", "retest"))
    parser.add_argument(
        "--replay-city-retest",
        action="store_true",
        help="Replay the separate completed city retest capture",
    )
    parser.add_argument(
        "--sales-split",
        choices=("fresh", "city-retest"),
        help="Live-only Milestone 9.7 split; preserve first and retest results separately",
    )
    parser.add_argument("--max-usd", type=limit)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.live and (args.attempt is None or args.max_usd is None):
        parser.error("--live requires an explicit --attempt and --max-usd.")
    if not args.live and (args.attempt is not None or args.max_usd is not None):
        parser.error("--attempt and --max-usd are live-only.")
    if args.replay_city_retest and not args.replay:
        parser.error("--replay-city-retest requires --replay.")
    if args.sales_split and (
        not args.live or args.attempt != ("first" if args.sales_split == "fresh" else "retest")
    ):
        parser.error(
            "--sales-split fresh requires --live --attempt first; city-retest requires retest."
        )
    headers = {}
    if args.live:
        settings = DeepSeekSettings()
        if not settings.enabled or settings.model != "deepseek-flash":
            parser.error("Live requires enabled deepseek-flash; the budget uses Flash pricing.")
        headers = {"Authorization": "Bearer " + settings.api_key.get_secret_value()}

    cases = HOLDOUT if args.live or args.replay else OFFLINE
    if args.replay_city_retest:
        cases = (HOLDOUT[-1],)
    if args.sales_split:
        cases = SALES_HOLDOUT if args.sales_split == "fresh" else (HOLDOUT[-1],)
    origin = "captured" if args.live else "replay" if args.replay else "reconstructed"
    frozen = json.loads(_encode({"version": VERSION, "cases": [asdict(case) for case in cases]}))
    digest = hashlib.sha256(_encode(frozen).encode()).hexdigest()
    tapes = {}
    replay_attempt = "retest" if args.replay_city_retest else "first"
    if args.replay:
        try:
            tapes = _replay_tapes(args.replay, cases, frozen, digest, replay_attempt)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            parser.error("Replay requires the complete selected holdout capture.")
    configure_postgres()
    budget = Budget(args.max_usd or 0)
    rows = []
    with (
        open(
            args.output, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
        ) as output,
        isolated_postgres() as (engine, _),
        EvaluationTransport() if args.live else nullcontext() as live,
    ):
        output.write(
            _encode({"frozen": frozen, "sha256": digest, "origin": origin, "attempt": args.attempt})
            + "\n"
        )
        output.flush()
        sessions = sessionmaker(bind=engine)
        for case in cases:
            row = {"name": case.name, "calls": [], "origin": origin, "attempt": args.attempt}
            fixture = partial(reconstruct, case) if args.offline else None
            exchange = Exchange(
                case,
                budget,
                live,
                tapes.get(case.name),
                row["calls"],
                extraction_fixture=fixture,
                extraction_only=True,
            )
            started = perf_counter()
            try:
                exercise(sessions, case, exchange, headers, row)
                if args.replay and len(row["calls"]) != len(tapes[case.name]):
                    raise ValueError("Incomplete recording replay.")
            except BudgetStop:
                row["failure"] = "budget"
            except Exception as error:  # noqa: BLE001 - never report provider headers or SQL parameters
                row["failure"] = type(error).__name__
            row["seconds"] = perf_counter() - started
            grade(case, row)
            rows.append(row)
            output.write(_encode(row) + "\n")
            output.flush()
            print(case.name, "PASS" if row["passed"] else row.get("failure", "FAIL"))
            if row.get("failure") or len(row.get("checkpoints", [])) < len(case.turns):
                break
            if any(
                turn.get("route") == "independent_worker" and not turn.get("job_done")
                for turn in row["turns"]
            ):
                break
        totals = summarize(cases, rows, budget)
        sales_checks = [
            passed
            for row in rows
            for name, passed in row.get("checks", {}).items()
            if name.startswith("sales:")
        ]
        if sales_checks:
            totals["sales_checks"] = [sum(sales_checks), len(sales_checks)]
        if args.replay:
            totals["captured_attempt"] = replay_attempt
            totals["captured_usage_cost_usd"] = sum(
                call["estimated_usd"] for row in rows for call in row["calls"]
            )
        safeguard = [
            passed
            for row in rows
            for key, passed in row.get("checks", {}).items()
            if key.startswith("city_safeguard:")
        ]
        if safeguard:
            totals["city_safeguard"] = [sum(safeguard), len(safeguard)]
        output.write(_encode({"summary": totals, "origin": origin, "attempt": args.attempt}) + "\n")
        print(f"Exact cases: {totals['cases_passed'][0]}/{len(cases)}. Report: {args.output}")
    return 0 if totals["cases_passed"] == [len(cases), len(cases)] else 1


if __name__ == "__main__":
    raise SystemExit(main())
