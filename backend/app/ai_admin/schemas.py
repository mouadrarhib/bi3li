from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.customer_intelligence.outcomes import ProcessingOutcome

type Money = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000_000_000)]
type Rate = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_limit: Money | None
    monthly_limit: Money | None


class GlobalSettings(Limits):
    enabled: bool = Field(strict=True)

    @model_validator(mode="after")
    def require_limits(self) -> "GlobalSettings":
        if self.enabled and (self.daily_limit is None or self.monthly_limit is None):
            raise ValueError("Set both global limits before enabling AI.")
        return self


class AccountSettings(Limits):
    paused: bool = Field(strict=True)


class PriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,128}$")
    cached_input: Rate
    uncached_input: Rate
    output: Rate

    @model_validator(mode="after")
    def validate_prices(self) -> "PriceInput":
        if not (0 <= self.cached_input <= self.uncached_input and self.uncached_input and self.output):
            raise ValueError("Set positive input/output rates and a cache rate no greater than uncached input.")
        return self


class Price(PriceInput):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime


class BudgetStatus(BaseModel):
    limit: int | None
    booked: int
    remaining: int | None
    alert: Literal[70, 90, 100] | None


class Account(BaseModel):
    id: UUID
    name: str
    email: str
    paused: bool
    daily: BudgetStatus
    monthly: BudgetStatus
    estimated: int


class UsageTotals(BaseModel):
    planned_or_booked: int = 0
    estimated: int = 0
    attempts: int = 0
    unknown_usage: int = 0
    incomplete_cost: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class UsageBucket(UsageTotals):
    label: str


class ExtractionIncident(BaseModel):
    occurred_at: datetime
    conversation_id: UUID
    message_id: UUID
    outcome: ProcessingOutcome
    issue_codes: list[str]


class AdminSnapshot(BaseModel):
    enabled: bool
    provider_model: str | None
    provider_enabled: bool
    price: Price | None
    total: UsageTotals
    daily_budget: BudgetStatus
    monthly_budget: BudgetStatus
    accounts: list[Account]
    features: list[UsageBucket]
    daily: list[UsageBucket]
    monthly: list[UsageBucket]
    outcomes: dict[str, int]
    extraction_incidents: list[ExtractionIncident]
    mean_latency_ms: int | None
