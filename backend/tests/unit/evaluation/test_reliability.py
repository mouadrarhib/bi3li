import json
from unittest.mock import Mock

import httpx
import pytest

from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.reply_suggestions.prompts import SUGGEST_REPLY
from evaluation.meter import Budget, BudgetStop, Exchange
from evaluation.reliability import limit
from evaluation.scenarios import REGRESSION
from evaluation.scorecard import expected, grade


def test_meter_reconciles_cached_and_reasoning_tokens_before_next_attempt():
    response = {
        "choices": [
            {
                "message": {"content": "{}", "reasoning_content": "not recorded"},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "prompt_cache_hit_tokens": 80,
            "prompt_cache_miss_tokens": 20,
            "completion_tokens": 35,
            "completion_tokens_details": {"reasoning_tokens": 30},
        },
    }
    calls = []
    budget = Budget(limit("0.05"))
    transport = Mock(spec=httpx.HTTPTransport)
    transport.handle_request.return_value = httpx.Response(200, json=response)
    exchange = Exchange(REGRESSION[0], budget, transport, None, calls)
    with httpx.Client(transport=httpx.MockTransport(exchange)) as client:
        provider = DeepSeekExtractor(client, model="deepseek-flash")
        assert provider.complete_json(SUGGEST_REPLY, {}, max_tokens=512).raw_json == "{}"
        assert budget.spent == 80 * 6 + 20 * 300 + 35 * 1200
        assert calls[0]["usage"]["reasoning_tokens"] == 30
        assert "not recorded" not in json.dumps(calls)
        budget.limit = budget.spent + 1
        with pytest.raises(BudgetStop):
            provider.complete_json(SUGGEST_REPLY, {}, max_tokens=512)
        transport.handle_request.assert_called_once()


def test_timeout_keeps_entire_reservation_and_blocks_retry():
    budget = Budget(limit("0.05"))
    transport = Mock(spec=httpx.HTTPTransport)
    transport.handle_request.side_effect = httpx.ReadTimeout("no usage")
    exchange = Exchange(REGRESSION[0], budget, transport, None, [])
    with httpx.Client(transport=httpx.MockTransport(exchange)) as client:
        provider = DeepSeekExtractor(client, model="deepseek-flash")
        with pytest.raises(ExtractionError):
            provider.complete_json(SUGGEST_REPLY, {}, max_tokens=512)
        assert budget.spent > 512 * 1200
        budget.limit = 2 * budget.spent - 1
        with pytest.raises(BudgetStop):
            provider.complete_json(SUGGEST_REPLY, {}, max_tokens=512)
        transport.handle_request.assert_called_once()


def test_submitted_activity_cannot_mask_duplicate_missing_or_unapproved_content():
    case = REGRESSION[1]
    oracle = expected(case)
    photo = oracle["attachments"][0]
    row = {
        "expected": oracle,
        "activities": ["submitted"],
        "reviews": [{"safe": True}],
        "model_links": oracle["links"],
        "calls": [],
        "uploads": [photo, photo],
        "outgoing": ["sent", "sent"],
        "dispatch": [
            {"authorized": True, "item": photo, "result": "submitted", "caption": "Invented offer"}
        ]
        * 2,
        "suggestion": {"supporting_resource_ids": oracle["resources"]},
    }
    grade(case, row)
    assert not row["passed"] and not row["selection"]
    assert row["duplicates"] == 1 and row["unauthorized"] == 1 and row["unapproved_copy"]
