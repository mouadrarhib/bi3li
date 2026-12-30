import json

import httpx
import pytest

from evaluation.grouped_compare import compare, prepare
from evaluation.meter import Budget, BudgetStop


def test_pair_preflight_and_first_attempt_isolation():
    plans = prepare()
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        assert payload["thinking"] == {"type": "enabled"}
        calls.append(payload["messages"][1])
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"v":3,"items":[]}'}, "finish_reason": "stop"}]
            },
        )

    with httpx.MockTransport(respond) as transport:
        with pytest.raises(BudgetStop):
            next(compare(plans, Budget(15_000_000), transport))
        assert not calls
        rows = list(compare(plans, Budget(1_000_000_000), transport))
    assert len(rows) == len(calls) == 12 and calls[::2] == calls[1::2]
    assert rows[0]["status"] == 503 and not any(row["semantic"] for row in rows)
    assert json.loads(calls[2]["content"])["prior"]["f1"]["value"] == 25000
    assert [r["arm"] for r in rows[:4]] == ["flat", "grouped", "grouped", "flat"]
