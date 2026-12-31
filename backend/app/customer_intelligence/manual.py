"""Salesperson annotations, independent of evidence admitted by V2."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args
from uuid import UUID

from pydantic import ConfigDict, TypeAdapter, ValidationError

from app.customer_intelligence.fiche_schemas import FactValue, FieldValue, ManualChange
from app.customer_intelligence.sales_schemas import ManualSalesChange
from app.customer_intelligence.schemas import Detail, FactPayload, MoneyFact

FOLLOW_UP_FIELDS = ("next_action", "follow_up_notes")
_STRICT = ConfigDict(strict=True)
_FACT_VALUES = {
    name: TypeAdapter(model.model_fields["value"].rebuild_annotation(), config=_STRICT)
    for model in get_args(get_args(FactPayload)[0])
    for name in get_args(model.model_fields["field"].annotation)
    if name != "email"  # This provider field holds a source-local token, not an email address.
}
_FOLLOW_UP_VALUES = TypeAdapter(Detail, config=_STRICT)
_DECISIONS = {
    "lender_decision": TypeAdapter(Literal["approved", "declined", "conditional"], config=_STRICT),
    "financing_eligibility": TypeAdapter(Literal["eligible", "ineligible", "needs_review"], config=_STRICT),
}
_MONEY_FIELDS = frozenset(get_args(MoneyFact.model_fields["field"].annotation))
BUDGET_FIELDS = ("budget_min", "budget_max")


class InvalidFieldEdit(ValueError):
    """User-provided input cannot be applied to this field."""


class StaleFiche(ValueError):
    """The ledger has advanced since the caller read it."""


@dataclass(frozen=True)
class ManualEdit:
    id: UUID
    actor_id: UUID
    timestamp: datetime
    change: ManualChange


@dataclass(frozen=True)
class ManualSalesEdit:
    id: UUID
    actor_id: UUID
    timestamp: datetime
    change: ManualSalesChange


def manual_value(field: str, value: FactValue, observation_id: UUID) -> FieldValue:
    """Use the fact's value constraints without producing an evidence claim."""
    if field in FOLLOW_UP_FIELDS:
        validator = _FOLLOW_UP_VALUES
    else:
        validator = _DECISIONS.get(field) or _FACT_VALUES[field]
    try:
        normalized = validator.validate_python(value)
    except ValidationError:
        raise InvalidFieldEdit("Invalid value for this field.") from None
    return FieldValue(
        value=normalized,
        currency="MAD" if field in _MONEY_FIELDS else None,
        observation_id=str(observation_id),
    )
