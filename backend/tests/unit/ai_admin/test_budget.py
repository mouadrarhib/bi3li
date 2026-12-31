import pytest

from app.ai_admin.report import budget
from app.ai_admin.service import Rates, Usage


@pytest.mark.parametrize(("spent", "expected"), [(69, None), (70, 70), (89, 70), (90, 90), (100, 100), (110, 100)])
def test_alert_thresholds_use_booked_cost(spent, expected):
    result = budget(100, spent)
    assert result.alert == expected and result.remaining == max(0, 100 - spent)


def test_estimates_use_reported_counts_without_double_billing_reasoning():
    rates = Rates(6, 300, 1200)
    usage = Usage.parse({"usage": {
        "prompt_tokens": 100, "completion_tokens": 25, "prompt_cache_hit_tokens": 80,
        "prompt_cache_miss_tokens": 20, "completion_tokens_details": {"reasoning_tokens": 20},
    }})
    assert usage.reasoning_tokens == 20
    assert rates.estimate(usage) == 36_480
    assert rates.estimate(Usage(100, 25)) == 60_000
    assert rates.estimate(Usage(100, 25, cache_miss_tokens=20)) == 36_480


def test_incomplete_or_inconsistent_usage_has_no_reliable_cost():
    rates = Rates(6, 300, 1200)
    assert rates.estimate(Usage.parse({"usage": {"prompt_tokens": True, "completion_tokens": 0}})) is None
    assert rates.estimate(Usage(10, 5, cache_hit_tokens=15)) is None
    assert rates.estimate(Usage(10, 5, cache_hit_tokens=5, cache_miss_tokens=7)) is None
