from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.commercial.projection import PaymentBucket
from app.commercial.schemas import TIMEZONE, AccountIdentity, CustomerIdentity, PeriodScope

type Metric = Literal[
    "new_customers", "active_conversations", "unread_messages", "unread_conversations",
    "assistance_customers", "assistance_conversations", "pending_quotations", "documents",
    "payment_methods", "vehicle_interests", "sales_stages", "outcomes", "callbacks",
    "overdue_callbacks", "blocked_callbacks", "follow_ups", "upcoming_follow_ups", "await_information",
]
type PipelineStage = Literal["new", "qualified", "test_drive", "proposal", "negotiation", "unassigned"]
type Outcome = Literal["won", "lost"]
type DocumentBucket = Literal["requested", "received"]

PAYMENT_BUCKETS = ("cash", "financing", "leasing", "other", "mixed", "unspecified")
PIPELINE_STAGES = ("new", "qualified", "test_drive", "proposal", "negotiation", "unassigned")
OUTCOMES = ("won", "lost")
DOCUMENT_BUCKETS = ("requested", "received")
BUCKETS = {
    "payment_methods": PAYMENT_BUCKETS, "sales_stages": PIPELINE_STAGES,
    "outcomes": OUTCOMES, "documents": DOCUMENT_BUCKETS,
}


class DrilldownFilters(PeriodScope):
    bucket: str | None = Field(default=None, min_length=1, max_length=512)
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=512)

    def accepts_bucket(self, metric: Metric) -> bool:
        if metric in BUCKETS:
            return self.bucket in BUCKETS[metric]
        if metric == "vehicle_interests":
            if self.bucket == "unknown":
                return True
            return bool(self.bucket and self.bucket.startswith(("model:", "unresolved:")))
        return self.bucket is None


class ReportingWindow(BaseModel):
    start_date: date
    end_date: date
    from_at: datetime
    until: datetime

    @model_validator(mode="after")
    def ordered_dates(self) -> Self:
        if self.start_date > self.end_date:
            raise ValueError("Reporting dates are out of order.")
        return self


class ActivityCounts(BaseModel):
    new_customers: int
    active_conversations: int
    outcomes: dict[Outcome, int]


class VehicleInterest(BaseModel):
    bucket: str
    label: str | None
    count: int


class CurrentCounts(BaseModel):
    unread_messages: int
    unread_conversations: int
    assistance_customers: int
    assistance_conversations: int
    pending_quotations: int
    callbacks: int
    overdue_callbacks: int
    blocked_callbacks: int
    follow_ups: int
    upcoming_follow_ups: int
    await_information: int
    documents: dict[DocumentBucket, int]
    payment_methods: dict[PaymentBucket, int]
    vehicle_interests: list[VehicleInterest]
    sales_stages: dict[PipelineStage, int]


class CommercialSummary(BaseModel):
    timezone: Literal["Africa/Casablanca"] = TIMEZONE
    as_of: datetime
    window: ReportingWindow
    activity: ActivityCounts
    current: CurrentCounts


class DrilldownItem(BaseModel):
    id: str
    customer: CustomerIdentity
    account: AccountIdentity | None
    conversation_id: UUID | None
    project_id: str | None
    record_id: str | None
    control: Literal["assistance", "fiche_quotation", "fiche_sales_record", "fiche_project"] | None
    label: str | None
    recorded_at: datetime | None
    count: int


class DrilldownPage(BaseModel):
    timezone: Literal["Africa/Casablanca"] = TIMEZONE
    as_of: datetime
    window: ReportingWindow
    metric: Metric
    bucket: str | None
    total: int
    items: list[DrilldownItem]
    next_cursor: str | None
