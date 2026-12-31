from datetime import date, datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.assistance.schemas import AssistanceReason
from app.customer_intelligence.sales_schemas import TaskAction

TIMEZONE = "Africa/Casablanca"
type Period = Literal["today", "yesterday", "last_7_days", "last_30_days", "custom"]
type SalesStage = Literal[
    "new", "qualified", "test_drive", "proposal", "negotiation", "won", "lost",
]
type ActionType = TaskAction | Literal[
    "assistance", "quotation_request", "document_receipt", "document_verification",
]
type ActionStatus = Literal["active", "pending", "scheduled", "open", "requested", "received"]


class Priority(StrEnum):
    OVERDUE = "overdue"
    TODAY = "today"
    UNDATED = "undated"
    UPCOMING = "upcoming"


class CommercialScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: UUID | None = None
    label_id: UUID | None = None
    model_id: UUID | None = None
    sales_stage: SalesStage | Literal["unassigned"] | None = None


class PeriodScope(CommercialScope):
    period: Period | None = None
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def iso_date(cls, value: str | date | None) -> date | None:
        if isinstance(value, str):
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError("Dates must use YYYY-MM-DD.")
            return parsed
        return value

    @model_validator(mode="after")
    def check_period(self) -> Self:
        if self.period == "custom":
            if self.start_date is None or self.end_date is None or self.start_date > self.end_date:
                raise ValueError("Custom period requires an ordered start_date and end_date.")
        elif self.start_date is not None or self.end_date is not None:
            raise ValueError("Dates require period=custom.")
        return self


class ActionFilters(PeriodScope):
    action_type: ActionType | None = None
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=512)


class CustomerIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    profile_name: str | None
    phone_number: str


class AccountIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str | None
    phone_number: str


class VehicleContext(BaseModel):
    id: str
    model: str | None
    model_id: UUID | None


class ProjectContext(BaseModel):
    id: str
    sales_stage: SalesStage | None
    vehicles: list[VehicleContext]


class CallbackPermission(BaseModel):
    status: Literal["allowed", "refused", "unknown"]
    blocked: bool
    reason: Literal["permission_refused", "permission_missing"] | None


class ActionNavigation(BaseModel):
    path: str
    control: Literal["assistance", "fiche_sales_record", "fiche_quotation"]
    record_id: str
    revision: int
    message_id: UUID | None = None


class CommercialAction(BaseModel):
    id: str
    customer: CustomerIdentity
    account: AccountIdentity
    conversation_id: UUID
    action_type: ActionType
    status: ActionStatus
    priority: Priority
    title: str | None = None
    created_at: datetime
    due_at: datetime | None = None
    project: ProjectContext | None = None
    vehicle_id: str | None = None
    assistance_reasons: list[AssistanceReason] = Field(default_factory=list)
    callback_permission: CallbackPermission | None = None
    navigation: ActionNavigation


class ActionCounts(BaseModel):
    total: int
    customers: int
    conversations: int
    blocked_callbacks: int
    by_priority: dict[Priority, int]
    by_type: dict[ActionType, int]


class ActionPage(BaseModel):
    timezone: Literal["Africa/Casablanca"] = TIMEZONE
    as_of: datetime
    items: list[CommercialAction]
    counts: ActionCounts
    next_cursor: str | None
