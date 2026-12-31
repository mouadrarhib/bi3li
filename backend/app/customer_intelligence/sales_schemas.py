"""Salesperson-controlled dossier workflow and deterministic read models."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)

type Notes = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]+$"),
]
type Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"),
]
type Scope = Annotated[str, StringConstraints(min_length=1, max_length=80)]
type TaskAction = Literal["callback", "await_information", "quotation", "follow_up"]
type TaskStatus = Literal["pending", "scheduled", "completed", "cancelled"]
type DocumentStatus = Literal["requested", "received", "verified"]


class SalesItem(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    title: Title
    opportunity_id: Scope | None = None
    notes: Notes | None = None


class Task(SalesItem):
    kind: Literal["task"]
    action: TaskAction
    status: TaskStatus
    due_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def scheduled_due_date(self) -> "Task":
        if self.status == "scheduled" and self.due_at is None:
            raise ValueError("A scheduled action requires a due date.")
        return self


class Document(SalesItem):
    kind: Literal["document"]
    status: DocumentStatus


type SalesEntry = Annotated[Task | Document, Field(discriminator="kind")]


class SaveSalesEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    expected_revision: StrictInt = Field(ge=0, le=2**63 - 1)
    id: UUID | None = None
    entry: SalesEntry


class ManualSalesChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["sales_entry"] = "sales_entry"
    id: UUID
    entry: SalesEntry


class SalesHistoryEntry(BaseModel):
    entry: SalesEntry
    recorded_at: datetime


class SalesRecord(BaseModel):
    id: UUID
    entry: SalesEntry
    history: list[SalesHistoryEntry]


class SummaryGroup(BaseModel):
    id: str
    fields: list[str]


class ProjectSummary(SummaryGroup):
    vehicles: list[SummaryGroup]
    signals: list[str]


class SalesSummary(BaseModel):
    identity: list[str]
    projects: list[ProjectSummary]
    historical_vehicle_count: int
    disputed_count: int


class MissingInformation(BaseModel):
    field: str
    opportunity_id: str
    vehicle_id: str | None = None
    status: Literal["unknown", "disputed"]


class Recommendation(BaseModel):
    kind: Literal[
        "callback",
        "quotation",
        "review_questions",
        "verify_document",
        "confirm_model",
        "clarify_information",
        "review_progress",
    ]
    opportunity_id: str | None = None
    field: str | None = None


class SalesAssistance(BaseModel):
    summary: SalesSummary
    missing: list[MissingInformation]
    reported_missing_event_ids: list[str]
    unanswered_event_ids: list[str]
    records: list[SalesRecord]
    callback_permission: bool | None
    recommendation: Recommendation | None


class SavedSalesEntry(BaseModel):
    id: UUID
    revision: int
