import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.service import ConversationAnalysis
from evaluation.corpus import DEVELOPMENT
from evaluation.run import Checks, acceptance, main, replay


def test_all_417_state_checks_and_offline_controls_are_mandatory():
    assert len(DEVELOPMENT) == 20
    assert sum(len(turn.checks) for turns in DEVELOPMENT.values() for turn in turns) == 96
    with patch("httpx.Client.send", side_effect=AssertionError("Network access")):
        checks = acceptance()
    assert checks.failed == []
    assert checks.passed == checks.total == 268


def test_failed_gate_stops_before_any_provider_replay(monkeypatch):
    monkeypatch.setattr("sys.argv", ["evaluation.run", "--replay", "recording.jsonl"])
    with (
        patch("evaluation.run.acceptance", return_value=Checks(96, ["wrong city"])),
        patch("evaluation.run.replay") as replay_recording,
    ):
        assert main() == 1
        replay_recording.assert_not_called()


def test_malformed_benchmark_completions_cannot_authorize_decisions(customer):
    path = Path(__file__).parent / "fixtures" / "benchmark_malformed.json"
    malformed = json.loads(path.read_text())
    analysis = ConversationAnalysis()
    turns = DEVELOPMENT["partner-corsa"][1:]
    for index, (turn, raw) in enumerate(zip(turns, malformed, strict=True), 1):
        result = analysis.submit(customer(turn.text, str(index)), json.dumps(raw))
        assert result.issues
        state = analysis.state
        assert state.calls_allowed is None and not state.drafts
        assert not state.quotations and not state.vehicles
        assert not lead_score(state)
        assert not customer_summary(state)


def write_trace(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "trace.jsonl"
    path.write_text("".join(f"{json.dumps(row)}\n" for row in rows))
    return path


def test_manual_and_recorded_inputs_do_not_get_credit_for_backend_recovery(tmp_path):
    case = "arabic-consent"
    claim = {
        "source_message_id": "1",
        "source_part": "text",
        "revision": 1,
        "operation": "record_event",
        "operation_id": "consent",
        "subject": "customer",
        "modality": "asserted",
        "basis": "confirmed",
        "confidence_score": 1.0,
        "event": {"kind": "call_requested"},
        "evidence": DEVELOPMENT[case][0].text,
    }
    raw = {"schema_version": "2", "operations": [claim]}
    path = write_trace(
        tmp_path,
        [
            {"case": case, "turn": 1, "output": raw},
            {
                "case": case,
                "turn": 2,
                "response": {
                    "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]
                },
                "checks": {"consent:call:true": True},
            },
            {
                "case": case,
                "turn": 3,
                "response": {
                    "choices": [
                        {"finish_reason": "length", "message": {"content": json.dumps(raw)}}
                    ]
                },
            },
        ],
    )
    metrics, state = replay(path)
    assert metrics.expected == 2 and metrics.proposed == 2
    assert metrics.matched == metrics.matched_with_citation == 1
    assert metrics.contract_issue_turns == 1
    assert state.total == 7 and state.passed == 3
    assert state.failed == [
        f"{case}/{turn}: {check}"
        for turn in (2, 3)
        for check in ("consent:call:false", "!draft:call")
    ]


def test_archived_aliases_are_not_rewritten_to_the_current_turn(tmp_path):
    rows = []
    for turn, city in enumerate(("Rabat", "Salé"), 1):
        completion = {
            "summary": "An unchecked summary.",
            "events": [{"id": 1, "event": "profile", "fields": {"city": city}}],
        }
        rows.append(
            {
                "case": "city-correction",
                "turn": turn,
                "source_aliases": {"1": 1, "2": 2},
                "calls": [{"raw_completion": json.dumps(completion)}],
                "persisted": {"customer_profiles": [{"city": "Salé"}]},
            }
        )
    metrics, state = replay(write_trace(tmp_path, rows))
    assert metrics.matched == 2 and metrics.matched_with_citation == 1
    assert metrics.contract_issue_turns == 2
    assert "city-correction/1: profile:city:Rabat" in state.failed
    assert "city-correction/2: profile:city:Salé" in state.failed


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"case": "price-not-quote", "turn": 1, "output": {}}],
        [{"case": "loan-question", "turn": 1, "output": {}}] * 2,
        [{"case": "missing", "turn": 1, "output": {}}],
        [{"case": "loan-question", "turn": 1, "fixture": "different", "output": {}}],
        [{"case": "loan-question", "turn": 1, "response": {}, "output": {}}],
    ],
)
def test_invalid_recordings_cannot_silently_skip_checks(tmp_path, rows):
    with pytest.raises(ValueError):
        replay(write_trace(tmp_path, rows))
