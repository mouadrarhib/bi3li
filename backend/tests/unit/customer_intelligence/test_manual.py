from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.customer_intelligence.fiche_schemas import EditFicheField
from app.customer_intelligence.manual import InvalidFieldEdit, manual_value


@pytest.mark.parametrize(
    ("field", "value", "expected", "currency"),
    [
        ("city", "  Salé ", "Salé", None),
        ("has_trade_in", False, False, None),
        ("financing_duration", 36, 36, None),
        ("monthly_payment", "3000.50", "3000.50", "MAD"),
        ("desired_options", ["Automatic", "Bluetooth"], ["Automatic", "Bluetooth"], None),
        ("next_action", "Send dealership details for review", "Send dealership details for review", None),
    ],
)
def test_manual_value_validates_using_the_field_contract(field, value, expected, currency):
    edit_id = uuid4()

    result = manual_value(field, value, edit_id)

    assert result.value == expected
    assert result.currency == currency
    assert result.observation_id == str(edit_id)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("city", " "),
        ("financing_duration", "36"),
        ("down_payment", True),
        ("budget_min", "-1"),
        ("sales_stage", "invented"),
        ("desired_options", ["Bluetooth"] * 13),
        ("next_action", "x" * 501),
    ],
)
def test_manual_value_rejects_invalid_types_lengths_and_ranges(field, value):
    with pytest.raises(InvalidFieldEdit, match="Invalid value"):
        manual_value(field, value, uuid4())


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "set"},
        {"action": "set", "value": None},
        {"action": "clear", "value": None},
        {"action": "unlock", "value": "Rabat"},
        {"action": "clear", "actor_id": str(uuid4())},
        {"action": "set", "value": 12.5},
        {"action": "clear", "expected_revision": True},
    ],
)
def test_manual_edit_requires_explicit_actions_and_disallows_supplied_actor(payload):
    with pytest.raises(ValidationError):
        EditFicheField.model_validate({"expected_revision": 1, **payload})
