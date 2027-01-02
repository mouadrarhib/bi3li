"""Provider wire types. Share the business vocabulary and value constraints with V2."""

from functools import reduce
from operator import or_
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from app.customer_intelligence import schemas as v2

Scope = Annotated[str, Field(pattern=r"^[ovn][1-9][0-9]*$", max_length=12)]
History = Annotated[str, Field(pattern=r"^h[1-8]$")]
FactTarget = Annotated[str, Field(pattern=r"^f[1-9][0-9]*$", max_length=12)]
EventTarget = Annotated[str, Field(pattern=r"^e[1-9][0-9]*$", max_length=12)]
RetractionTarget = Annotated[str, Field(pattern=r"^[feovr][1-9][0-9]*$", max_length=12)]
Catalog = Annotated[str, Field(pattern=r"^c[1-9][0-9]*$", max_length=12)]
Quote = Annotated[str, Field(pattern=r"^[qn][1-9][0-9]*$", max_length=12)]
Mention = Annotated[
    str, Field(min_length=1, max_length=120, pattern=r"^[^\s\x00](?:[^\x00]*[^\s\x00])?$")
]
PLAN_FIELDS = frozenset(
    field
    for model in get_args(get_args(v2.FactPayload)[0])
    if "opportunity_id" in model.model_fields and "vehicle_id" not in model.model_fields
    for field in get_args(model.model_fields["field"].annotation)
)
VEHICLE_FIELDS = frozenset(
    field
    for model in get_args(get_args(v2.FactPayload)[0])
    if "vehicle_id" in model.model_fields and model.model_fields["vehicle_id"].is_required()
    for field in get_args(model.model_fields["field"].annotation)
)


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


Excerpt = Annotated[
    str, Field(min_length=1, max_length=8192, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")
]


class Evidence(Wire):
    p: float = Field(ge=0, le=1, allow_inf_nan=False)
    by: Literal["customer", "salesperson"]
    mode: Literal["asserted", "question", "planned", "inferred"]
    ctx: list[History] | None = Field(default=None, min_length=1, max_length=8)


class Claim(Evidence):
    q: Excerpt


class Opportunity(Claim):
    type: Literal["opportunity"]
    start: int | None = Field(default=None, ge=0, lt=8192)


class Vehicle(Evidence):
    """The literal model is its own citation. An unnamed vehicle needs separate evidence."""

    type: Literal["vehicle"]
    model: Mention | None
    q: Excerpt | None = None
    on: Scope = Field(default=None)
    cat: Catalog | None = None
    start: int | None = Field(default=None, ge=0, lt=8192)
    correct: FactTarget = Field(default=None)

    @model_validator(mode="after")
    def check_identity(self) -> "Vehicle":
        if self.model is None:
            if not self.q or self.cat or self.correct:
                raise ValueError("Unnamed vehicles require a quote and cannot identify a model")
        elif self.q is not None and self.model not in self.q:
            raise ValueError("Conflicting model evidence")
        if self.correct and (self.on or self.start is not None):
            raise ValueError("A correction inherits the target scope")
        return self


class Clear(Claim):
    type: Literal["clear"]
    target: FactTarget


class Retract(Claim):
    type: Literal["retract"]
    target: RetractionTarget


class Outcome(Claim):
    type: Literal["resolve"]
    target: EventTarget
    resolution: v2.Resolution


class Fact(Claim):
    type: Literal["fact"]
    correct: FactTarget = Field(default=None)


class Event(Claim):
    type: Literal["event"]
    correct: EventTarget = Field(default=None)


def _observations(payload: object) -> tuple[type[Claim], ...]:
    """Project each discriminated V2 payload, excluding all technical identifiers."""
    variants = []
    for model in get_args(get_args(payload)[0]):
        if model is v2.ReportedStageFact:
            continue  # Legacy V2 observations remain readable. The CRM stage is manual-only.
        fields = model.model_fields
        attributes = {
            name: (info.annotation, info)
            for name, info in fields.items()
            if not name.endswith(("_id", "_ids"))
        }
        if model is v2.VehicleNameFact:
            attributes["field"] = (Literal["brand", "trim", "color"], ...)
        if model is v2.OpportunityEvent:
            kinds = get_args(fields["kind"].annotation)
            attributes["kind"] = (
                Literal[*[kind for kind in kinds if kind not in {"financing_approved", "financing_blocked"}]],
                ...,
            )
        if "opportunity_id" in fields and model is not v2.ComparisonEvent:
            attributes["on"] = (Scope | None, None)
        if model in (
            v2.PaymentMethodFact, v2.MoneyFact, v2.FinancingDurationFact,
            v2.ScopedPurchaseFact, v2.OpportunityEvent,
        ):
            attributes["owner_level"] = (Literal["purchase", "vehicle"], Field(default=None))
        if model is v2.CityFact:
            attributes["revision_basis"] = (
                Literal["assertion", "correction", "move"], Field(default=None)
            )
        if "vehicle_ids" in fields:
            attributes["vehicles"] = (list[Scope], Field(min_length=2, max_length=8))
        if "quotation_id" in fields:
            ref = Quote | Literal["new"] if model is v2.QuotationRequest else Quote
            attributes["quote"] = (ref, ...)
        base = Fact if "field" in fields else Event
        variants.append(create_model(model.__name__, __base__=base, **attributes))
    return tuple(variants)


Facts = Annotated[reduce(or_, _observations(v2.FactPayload)), Field(discriminator="field")]
Events = Annotated[reduce(or_, _observations(v2.EventPayload)), Field(discriminator="kind")]
Item = Annotated[
    Opportunity | Vehicle | Clear | Retract | Outcome | Facts | Events,
    Field(discriminator="type"),
]


class Envelope(Wire):
    v: Literal[3]
    items: list[object] = Field(max_length=v2.MAX_OPERATIONS)


class Extraction(Envelope):
    items: list[Item] = Field(max_length=v2.MAX_OPERATIONS)
