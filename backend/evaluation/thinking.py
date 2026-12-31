"""Paired extraction benchmark. Never feed either arm's predictions to later turns."""

import argparse
import hashlib
import json
import os
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from statistics import median
from uuid import UUID

import httpx

from app.core.config import DeepSeekSettings
from app.customer_intelligence.contract import _unique_object, proposed_catalog_id
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.v3_schema import Extraction
from app.resource_library.schemas import CatalogVehicle
from evaluation.equivalence import SCORING_VERSION, reviewed_checks
from evaluation.meter import Budget, BudgetStop, Exchange, usage_cost
from evaluation.reliability import limit
from evaluation.scenarios import Case, Turn
from evaluation.transport import EvaluationTransport

CASES = Path(__file__).with_name("thinking_cases.json")
REVIEW = Path(__file__).with_name("thinking_review.json")
MODES = ("enabled", "disabled")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def check(expected, before, receipt, state):
    """Strict trial-specific labels, independent of the sample wire responses."""
    records = receipt.operations
    facts = [b for b in records if b.field]
    events = [b for b in records if b.kind]
    models = [b for b in facts if b.field == "model"]
    checks = {
        "models": sorted(b.value for b in models) == sorted(expected.get("models", [])),
        "catalog": all(
            str(proposed_catalog_id(b.operation)) == expected.get("catalog_id") for b in models
        ),
        "events": sorted(b.kind for b in events) == sorted(expected.get("events", [])),
        "no_extra_facts": all(b.field == "model" or b.field in expected for b in facts),
        "no_conflict": not state.conflicts,
    }
    for name in ("first_name", "city"):
        if name in expected:
            checks[name] = name in state.profile and state.profile[name].value == expected[name]
    for channel in ("message", "call"):
        if channel in expected:
            checks[channel] = state.permission(channel) is expected[channel]
    if "vehicle" in expected:
        checks["owner"] = any(
            b.vehicle_id in state.vehicles
            and "model" in state.vehicles[b.vehicle_id]
            and state.vehicles[b.vehicle_id]["model"].value == expected["vehicle"]
            for b in events
        )
    if "retain" in expected:
        checks["history"] = any(
            "model" in v and v["model"].value == expected["retain"] for v in state.vehicles.values()
        )
    for field in ("down_payment", "intended_usage"):
        if field in expected:
            allowed = expected[field] if isinstance(expected[field], list) else [expected[field]]
            checks[field] = any(
                b.field == field
                and str(b.value) in {str(v) for v in allowed}
                and b.vehicle_id is None
                and b.opportunity_id in state.vehicle_owners.values()
                and state.opportunities[b.opportunity_id].get(field) == b
                for b in facts
            )
    if "financing_inquiry" in expected.get("events", []):
        checks["financing"] = any(
            b.kind == "financing_inquiry"
            and b.operation.modality == "question"
            and b.opportunity_id in state.vehicle_owners.values()
            for b in events
        )
    corrections = [b for b in records if b.operation.operation in {"correct_fact", "correct_event"}]
    if "correct" in expected:
        prior = [
            key for key, b in before.history.items() if (b.field or b.kind) == expected["correct"]
        ]
        checks["correction"] = (
            len(prior) == 1 and [b.operation.target_operation_id for b in corrections] == prior
        )
    else:
        checks["no_spurious_correction"] = not corrections
    return checks


def schema_valid(raw):
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_object)
        Extraction.model_validate_json(raw)
        return type(parsed["v"]) is int
    except (ValueError, TypeError, RecursionError):
        return False


def trial(
    prefix,
    source,
    case,
    expected,
    mode,
    sample,
    budget,
    live,
    headers,
    frozen,
    *,
    extractor=DeepSeekExtractor,
    validate=schema_valid,
):
    analysis = deepcopy(prefix)
    calls = []
    tape = (
        None
        if live
        else [
            {
                "phase": "extraction",
                "raw_json": sample,
                "finish_reason": "stop",
                "usage": {},
                "http_status": 200,
            }
        ]
    )
    exchange = Exchange(case, budget, live, tape, calls)

    def transport(request):
        payload = json.loads(request.content)
        if payload.pop("thinking") != {"type": mode} or calls:
            raise ValueError("Unexpected mode or repeated request")
        if frozen.setdefault("request", payload) != payload:
            raise ValueError("Paired request drift")
        if live and not frozen.get("reserved"):
            # Do not start a pair unless both maximum completions fit.
            probe = Budget(budget.limit, budget.spent)
            for _ in MODES:
                probe.reserve(len(request.content) + 1, payload["max_tokens"])
            frozen["reserved"] = True
        return exchange(request)

    row = {
        "mode": mode,
        "semantic": False,
        "accepted": False,
        "schema": False,
        "correction": False if "correct" in expected else None,
    }
    with httpx.Client(
        transport=httpx.MockTransport(transport), headers=headers, trust_env=False
    ) as client:
        provider = extractor(client, model="deepseek-flash", thinking=mode, extraction_version=3)
        try:
            completion = provider.complete(source)
        except ExtractionError:
            row["error"] = "provider"
        else:
            receipt = analysis.submit(
                source.message,
                completion.adapted.proposals,
                catalog={v.id: v for v in source.vehicle_catalog},
            )
            state = analysis.state
            strict = check(expected, source.state, receipt, state)
            checks = reviewed_checks(
                strict, expected.get("review", {}), source.state, receipt, state
            )
            row.update(
                strict_checks=strict,
                scoring_version=SCORING_VERSION,
                schema=validate(completion.raw_json),
                rejected=completion.adapted.rejected(receipt.keys),
                paths=completion.adapted.paths,
                issues=receipt.issues,
                accepted=not receipt.issues,
                checks=checks,
                semantic=all(checks.values()),
            )
            if "correct" in expected:
                row["correction"] = checks["correction"] and checks.get(
                    expected["correct"], checks["events"]
                )
    (call,) = calls
    row.update(
        raw=call["raw_json"],
        status=call["http_status"],
        finish=call["finish_reason"],
        usage=call["usage"],
        seconds=call["seconds"] if live else None,
        estimated_usd=call["estimated_usd"] if live else 0,
        reservation_only=live is not None and usage_cost(call["usage"]) is None,
    )
    return row, analysis


def sample_wire(turn, sample):
    base = {"by": "customer", "mode": "asserted", "p": 0.96}
    items = [(base if item.get("model") else base | {"q": turn["text"]}) | item for item in sample]
    return json.dumps({"v": 3, "items": items}, ensure_ascii=False)


def pairs(budget, live=None, headers=None):
    index = 0
    reviews = json.loads(REVIEW.read_text())
    for fixture in json.loads(CASES.read_text()):
        case = Case(fixture["name"], tuple(Turn(t["text"]) for t in fixture["turns"]))
        prefix = ConversationAnalysis(case.name)
        vehicles = tuple(
            CatalogVehicle(id=UUID(int=i), make=name.split(" ", 1)[0], model=name.split(" ", 1)[1])
            for i, name in enumerate(fixture["catalog"], 1)
        )
        for number, turn in enumerate(fixture["turns"], 1):
            message = Message(
                source_message_id=str(number),
                source_part="voice_transcript" if turn.get("voice") else "text",
                speaker="customer",
                revision=1,
                text=turn["text"],
            )
            source = replace(prefix.prepare_extraction(message), vehicle_catalog=vehicles)
            expected = dict(turn["expected"])
            if "models" in expected:
                expected["catalog_id"] = str(vehicles[turn.get("catalog_index", 0)].id)
            review = reviews.get(f"{case.name}/{number}", {})
            if "labels" in review:
                expected["review"] = review["labels"]
            sample = sample_wire(turn, review.get("sample", turn["sample"]))
            frozen = {}
            order = MODES if index % 2 == 0 else MODES[::-1]
            # Validate the hand-authored prefix and capture the exact request before any live call.
            control, next_prefix = trial(
                prefix, source, case, expected, order[0], sample, budget, None, {}, frozen
            )
            if not all(control[k] for k in ("schema", "semantic", "accepted")):
                raise ValueError(
                    f"Invalid offline fixture {case.name}/{number}: {control['checks']}"
                )
            pair_id = digest([frozen["request"], expected])
            for mode in order:
                if live is None and mode == order[0]:
                    row = control
                else:
                    row, _ = trial(
                        prefix,
                        source,
                        case,
                        expected,
                        mode,
                        sample,
                        budget,
                        live,
                        headers or {},
                        frozen,
                    )
                yield dict(
                    case=case.name,
                    turn=number,
                    pair=pair_id,
                    expected=expected,
                    request=frozen["request"],
                    origin="live" if live else "fixture",
                    **row,
                )
            prefix = next_prefix
            index += 1


def summary(rows, modes=MODES, key="mode"):
    result = {}
    for mode in modes:
        arm = [r for r in rows if r[key] == mode]
        times = [r["seconds"] for r in arm if r["seconds"] is not None]
        result[mode] = {}
        for metric in ("schema", "accepted", "semantic", "correction"):
            values = [r[metric] for r in arm if r[metric] is not None]
            result[mode][metric] = [sum(values), len(values)]
        for metric in ("reasoning_tokens", "total_tokens", "prompt_tokens", "completion_tokens"):
            counts = [r["usage"].get(metric) for r in arm]
            result[mode][metric] = sum(counts) if counts and None not in counts else None
        result[mode].update(
            median_seconds=median(times) if times else None,
            estimated_usd=sum(r["estimated_usd"] for r in arm),
            reservations=sum(r["reservation_only"] for r in arm),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--offline", action="store_true")
    group.add_argument("--live", action="store_true")
    parser.add_argument("--max-usd", type=limit)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.live != bool(args.max_usd):
        parser.error("Supply a shared --max-usd only with authorized --live")
    headers = {}
    if args.live:
        settings = DeepSeekSettings()
        if settings.model != "deepseek-flash" or settings.extraction_version != 3:
            parser.error("This experiment requires deepseek-flash and V3")
        headers["Authorization"] = "Bearer " + settings.api_key.get_secret_value()
    budget = Budget(args.max_usd or 0)
    rows = []
    with (
        open(args.output, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as out,
        EvaluationTransport() if args.live else nullcontext() as live,
    ):
        stopped = False
        try:
            for row in pairs(budget, live, headers):
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
        except BudgetStop:
            stopped = True
        report = {
            "summary": summary(rows),
            "budget_stop": stopped,
            "reserved_or_spent_usd": budget.spent / 1e9,
            "fixture_hash": digest(json.loads(CASES.read_text())),
            "review_hash": digest(json.loads(REVIEW.read_text())),
        }
        print(json.dumps(report), file=out)
        print(json.dumps(report, indent=2))
        return int(
            stopped or any(not r["semantic"] or not r["schema"] or not r["accepted"] for r in rows)
        )


if __name__ == "__main__":
    raise SystemExit(main())
