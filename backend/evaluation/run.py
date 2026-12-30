"""Offline acceptance gate and optional, separately scored recording replay."""

import argparse
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pydantic import ValidationError

from app.customer_intelligence.contract import Proposals, parse_output
from app.customer_intelligence.decisions import lead_score
from app.customer_intelligence.schemas import (
    CorrectEvent,
    CorrectFact,
    Event,
    Fact,
    LocalReference,
    RecordEvent,
    SetFact,
)
from app.customer_intelligence.service import ConversationAnalysis
from evaluation.checks import SCORES, failures
from evaluation.corpus import DEVELOPMENT
from evaluation.fixtures import annotated, labels, source, with_faults
from evaluation.recordings import load, recorded_output


@dataclass
class Checks:
    total: int = 0
    failed: list[str] = field(default_factory=list)

    def add(self, case: str, index: int, count: int, errors: list[str]) -> None:
        self.total += count
        self.failed.extend(f"{case}/{index}: {error}" for error in errors)

    @property
    def passed(self) -> int:
        return self.total - len(self.failed)


def acceptance() -> Checks:
    checks = Checks()
    for case, turns in DEVELOPMENT.items():
        history = {}
        clean, faulty = ConversationAnalysis(case), ConversationAnalysis(case)
        first = {}
        for index, turn in enumerate(turns, 1):
            message = source(index, turn, history)
            history[message.source_message_id] = message
            if turn.manual_city is not None:
                for analysis in (clean, faulty):
                    analysis.set_manual_city(turn.manual_city or None)
            raw = annotated(case, index, turn, message, first)
            expected = parse_output(raw, message)
            reviewed = clean.submit(message, raw)
            if index == 1:
                first = reviewed.keys
            corrupted = faulty.submit(message, with_faults(raw, message))
            state, other = clean.state, faulty.state
            checks.add(case, index, len(turn.checks), failures(turn.checks, state))
            controls = {
                "reviewed atoms rejected or changed": (
                    not reviewed.issues
                    and not expected.issues
                    and {
                        item.operation.operation_id: item.operation for item in reviewed.operations
                    }
                    == {op.operation_id: op for op in expected.operations}
                ),
                "faults went undetected": bool(corrupted.issues),
                "corruption changed state": state == other,
                "incorrect lead score": lead_score(other) == SCORES[case][index - 1],
            }
            checks.add(
                case, index, len(controls), [name for name, ok in controls.items() if not ok]
            )
    return checks


def _recorded_labels(raw: str, proposals: Proposals) -> list[tuple]:
    """Legacy labels remain measurable, but only V2 may affect the backend state."""
    if proposals.issues == ("invalid_v2_envelope",):
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.keys() == {"facts", "events"}:
                facts = [Fact.model_validate(f) for f in data["facts"]]
                events = [Event.model_validate(e) for e in data["events"]]
                return [((f.field, f.value, f.vehicle), f) for f in facts] + [
                    ((e.kind,), e) for e in events
                ]
        except (ValidationError, TypeError):
            return []
    models = {
        op.fact.vehicle_id.local: op.fact.value
        for op in proposals.operations
        if isinstance(op, (SetFact, CorrectFact))
        and op.fact.field == "model"
        and isinstance(op.fact.vehicle_id, LocalReference)
    }
    result = []
    for op in proposals.operations:
        if isinstance(op, (RecordEvent, CorrectEvent)):
            result.append(((op.event.kind,), op))
        elif isinstance(op, (SetFact, CorrectFact)):
            model = None
            if op.fact.field in {"brand", "transmission", "fuel_type"}:
                ref = op.fact.vehicle_id
                model = models.get(ref.local) if isinstance(ref, LocalReference) else ref
            value = op.fact.value
            result.append(
                ((op.fact.field, tuple(value) if isinstance(value, list) else value, model), op)
            )
    return result


@dataclass
class ModelMetrics:
    turns: int = 0
    skipped: int = 0
    contract_issue_turns: int = 0
    expected: int = 0
    proposed: int = 0
    matched: int = 0
    matched_with_citation: int = 0


def replay(path: Path) -> tuple[ModelMetrics, Checks]:
    rows = load(path)
    metrics, checks = ModelMetrics(), Checks()
    for case, turns in DEVELOPMENT.items():
        if (case, 1) not in rows:
            continue
        history = {}
        analysis = ConversationAnalysis(case)
        for index, turn in enumerate(turns, 1):
            message = source(index, turn, history)
            history[message.source_message_id] = message
            if turn.manual_city is not None:
                analysis.set_manual_city(turn.manual_city or None)
            row = rows[case, index]
            raw = recorded_output(row, history)
            # Score before evidence checks or locally derived actions. Never give the
            # model credit for what was inferred, retained or repaired by the backend.
            facts, events = labels(case, index, turn, message)
            gold = {(f["field"], f["value"], f.get("vehicle")) for f in facts}
            gold.update((e["kind"],) for e in events)
            proposed = parse_output(raw, message)
            items = _recorded_labels(raw, proposed)
            metrics.turns += 1
            metrics.skipped += row.get("calls") == []
            metrics.contract_issue_turns += bool(proposed.issues)
            metrics.expected += len(gold)
            metrics.proposed += len(items)
            metrics.matched += len(gold & {label for label, _ in items})
            metrics.matched_with_citation += len(
                gold
                & {
                    label
                    for label, item in items
                    if item.key == message.key
                    and item.revision == message.revision
                    and item.evidence in message.text
                }
            )
            analysis.submit(message, raw)
            checks.add(case, index, len(turn.checks), failures(turn.checks, analysis.state))
    return metrics, checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, nargs="+", default=[])
    args = parser.parse_args()
    checks = acceptance()
    print(f"Offline backend: {checks.passed}/{checks.total} passed")
    if checks.failed or not checks.total:
        print("\n".join(checks.failed))
        return 1
    for path in args.replay:
        try:
            metrics, state = replay(path)
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            parser.error("Invalid recording. Supply JSONL for complete, unique fixture turns.")
        print(f"{path.name} parsed labels (before evidence checks): {json.dumps(asdict(metrics))}")
        print(f"Replay state: {state.passed}/{state.total} passed")
        if state.failed:
            print("\n".join(state.failed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
