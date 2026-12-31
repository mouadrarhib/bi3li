from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.notifications.scheduling import ReminderKind


class NotificationFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: UUID | None = None
    unread_only: bool = False
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=512)


class NotificationItem(BaseModel):
    id: UUID
    conversation_id: UUID
    record_id: str
    kind: ReminderKind | Literal["assistance"]
    control: Literal["assistance", "fiche_sales_record"]
    title: str | None
    customer: str
    account: str
    published_at: datetime
    due_at: datetime | None
    read_at: datetime | None
    state: Literal["active", "inactive", "checking"]
    call_status: Literal["allowed", "refused", "unknown"] | None


class NotificationCount(BaseModel):
    unread: int


class NotificationPage(NotificationCount):
    items: list[NotificationItem]
    next_cursor: str | None


class NotificationRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    read: StrictBool
