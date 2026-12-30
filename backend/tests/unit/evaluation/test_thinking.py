import json

import httpx
import pytest

from evaluation.meter import Budget, BudgetStop
from evaluation.thinking import pairs, summary


def test_matched_requests_do_not_inherit_a_failed_prediction():
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        mode = payload.pop("thinking")["type"]
        requests.append(payload)
        # Deliberately omit all state in one arm. Both second turns must still
        # refer to the same verified prior payment and same operation handle.
        raw = '{"v":3,"items":[]}' if mode == "enabled" else '{"items":[{}]}'
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "total_tokens": 140,
                    "completion_tokens_details": {
                        "reasoning_tokens": 30 if mode == "enabled" else 0
                    },
                },
            },
        )

    budget = Budget(1_000_000_000)
    with httpx.MockTransport(respond) as transport:
        rows = list(pairs(budget, transport))
    assert len(requests) == len(rows) == 20
    assert requests[::2] == requests[1::2]
    assert [row["mode"] for row in rows[:4]] == ["enabled", "disabled", "disabled", "enabled"]
    assert json.loads(requests[2]["messages"][1]["content"])["prior"]["f1"]["value"] == 25000
    report = summary(rows)
    assert report["enabled"]["schema"] == [10, 10]
    assert report["disabled"]["schema"] == [0, 10]
    assert report["enabled"]["semantic"] == [0, 10]
    assert report["enabled"]["correction"] == [0, 3]
    assert report["enabled"]["reasoning_tokens"] == 300
    assert report["disabled"]["reasoning_tokens"] == 0
    assert budget.spent == 20 * (100 * 300 + 40 * 1200)


def test_no_unpaired_calls_when_only_one_maximum_completion_fits():
    def forbidden(request):
        pytest.fail("Insufficient budget for a matched pair")

    with httpx.MockTransport(forbidden) as transport, pytest.raises(BudgetStop):
        next(pairs(Budget(15_000_000), transport))
