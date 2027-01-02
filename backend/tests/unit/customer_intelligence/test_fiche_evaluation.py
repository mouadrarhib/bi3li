from dataclasses import replace
from unittest.mock import Mock

import httpx
import pytest

from evaluation.fiche_cases import OFFLINE
from evaluation.fiche_score import Mark, differences, expectation, metrics, value_key
from evaluation.fiche_workflow import wire_checks
from evaluation.meter import Budget, Exchange


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, (False, False)),
        ('{"v": 3, "items": [}', (False, False)),
        ('{"v": 3, "items": [NaN]}', (False, False)),
        ('{"v": 3, "v": 3, "items": []}', (True, False)),
        ('{"v": 3.0, "items": []}', (True, False)),
        ('{"v": 3, "items": [{"type": "fact"}]}', (True, False)),
        ('{"v": 3, "items": []}', (True, True)),
    ],
)
def test_wire_checks_distinguish_json_from_v3(raw, expected):
    assert wire_checks(raw) == expected


def test_semantic_scores_distinguish_wrong_ownership_from_correct_values_and_count_inventions():
    budget = Mark(3, "p2/Express", "budget_max", value_key("budget_max", 150000, "MAD"))
    wrong_owner = replace(
        budget, owner="p2/Master", value=value_key("budget_max", "150000.00", "MAD")
    )
    invented = Mark(3, "p2/Express", "lender_decision", value_key("lender_decision", "approved"))

    result = metrics([([budget], [wrong_owner, invented])])

    assert result["by_field"]["budget_max"]["exact"]["recall"] == [0, 1]
    assert result["by_field"]["budget_max"]["value"]["precision"] == [1, 1]
    assert result["by_field"]["budget_max"]["ownership"]["precision"] == [0, 1]
    assert result["by_category"]["banking_eligibility"]["exact"]["unexpected"] == 1
    assert result["by_field"]["bank_relationship"]["exact"]["recall"] == [0, 0]


def test_wrong_correction_target_has_no_exact_credit_and_manual_edit_does_not_replace_evidence():
    extracted, final = expectation(OFFLINE[2])
    corrected = next(mark for mark in extracted if mark.turn == 4)
    wrong_target = replace(corrected, qualifier="correct:2")

    result = differences([corrected], [wrong_target])

    assert result == {"matched": [], "missing": [corrected], "unexpected": [wrong_target]}
    assert next(mark for mark in final if mark.field == "city").qualifier == "manual_override"
    assert corrected.value != next(mark for mark in final if mark.field == "city").value


def test_extraction_only_exchange_blocks_other_provider_phases_before_transport():
    live = Mock(spec=httpx.HTTPTransport)
    budget = Budget(100_000_000)
    calls = []
    exchange = Exchange(OFFLINE[0], budget, live, None, calls, extraction_only=True)
    request = httpx.Request(
        "POST",
        "https://api.deepseek.com/chat/completions",
        json={"model": "deepseek-flash", "messages": [{}, {"content": '{"automatic_items": []}'}]},
    )

    with pytest.raises(RuntimeError, match="non-extraction"):
        exchange(request)

    live.handle_request.assert_not_called()
    assert budget.spent == 0
    assert calls == []


def test_article_normalization_keeps_scope_and_strict_grade():
    usage = Mark(2, "p2/Van", "intended_usage", value_key("intended_usage", "la livraison"))
    shortened = replace(usage, value=value_key("intended_usage", "livraison"))
    scores = metrics([([usage], [shortened]), ([usage], [replace(shortened, owner="p2")])])
    assert scores["overall"]["exact"]["recall"] == [0, 2]
    assert scores["overall"]["article_normalized"]["recall"] == [1, 2]


def test_reviewed_finance_wording_keeps_owner_turn_and_modality():
    from evaluation.fiche_cases import HOLDOUT
    from evaluation.fiche_score import reviewed_wording_differences

    case = next(case for case in HOLDOUT if case.name == "fiche-finance-holdout")
    expected = Mark(2, "p2", "eligibility_support", value_key("eligibility_support", "عندي شهادة عمل"))
    reviewed = replace(expected, value=value_key("eligibility_support", "شهادة عمل"))
    assert not differences([expected], [reviewed])["matched"]
    assert reviewed_wording_differences(case, [expected], [reviewed])["matched"] == [expected]
    for actual in (
        replace(reviewed, owner="p2/Clio"),
        replace(reviewed, turn=3),
        replace(reviewed, qualifier="inferred"),
        replace(reviewed, value=value_key("eligibility_support", "يمكنني الحصول على شهادة عمل")),
    ):
        assert not reviewed_wording_differences(case, [expected], [actual])["matched"]
