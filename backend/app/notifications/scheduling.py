from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.customer_intelligence.sales import ACTIVE_TASKS
from app.customer_intelligence.sales_schemas import Document, SalesRecord, Task

type ReminderKind = Literal["callback_due", "follow_up_due", "overdue_action", "document_verification"]


class Reminder(BaseModel):
    kind: ReminderKind
    occurrence: int
    scheduled_for: datetime


def _deadline(entry: Task | Document) -> datetime | None:
    return entry.due_at if isinstance(entry, Task) and entry.status in ACTIVE_TASKS else None


def action_reminder(record: SalesRecord) -> Reminder | None:
    entry = record.entry
    if isinstance(entry, Document):
        if entry.status != "received":
            return None
        occurrence = len(record.history)
        while occurrence > 1 and record.history[occurrence - 2].entry.status == "received":
            occurrence -= 1
        return Reminder(
            kind="document_verification", occurrence=occurrence,
            scheduled_for=record.history[occurrence - 1].recorded_at,
        )

    due = _deadline(entry)
    if due is None:
        return None
    occurrence = len(record.history)
    while occurrence > 1 and _deadline(record.history[occurrence - 2].entry) == due:
        occurrence -= 1
    kind: ReminderKind = "overdue_action"
    if entry.status == "scheduled":
        if entry.action == "callback":
            kind = "callback_due"
        elif entry.action == "follow_up":
            kind = "follow_up_due"
    return Reminder(kind=kind, occurrence=occurrence, scheduled_for=due)
