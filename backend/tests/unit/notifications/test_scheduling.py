from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

from app.customer_intelligence.sales_schemas import Document, SalesHistoryEntry, SalesRecord, Task
from app.notifications.scheduling import action_reminder

DUE = datetime(2026, 3, 22, 23, tzinfo=UTC)


def record(*entries):
    return SalesRecord(id=uuid4(), entry=entries[-1], history=[
        SalesHistoryEntry(entry=entry, recorded_at=DUE + timedelta(minutes=index))
        for index, entry in enumerate(entries)
    ])


def test_unchanged_absolute_deadline_does_not_duplicate_and_rescheduling_starts_a_new_occurrence():
    action = Task(kind="task", action="callback", status="scheduled", title="Call", due_at=DUE)
    renamed = action.model_copy(update={
        "title": "Follow up the estimate", "due_at": DUE.astimezone(timezone(timedelta(hours=1))),
    })
    moved = action.model_copy(update={"due_at": DUE + timedelta(days=1)})

    assert action_reminder(record(action, renamed)).occurrence == 1
    assert action_reminder(record(action, renamed)).kind == "callback_due"
    assert action_reminder(record(action, renamed)).scheduled_for == DUE
    assert action_reminder(record(action, moved, renamed)).occurrence == 3
    assert action_reminder(record(action, action.model_copy(update={"status": "completed"}))) is None


def test_verification_notifies_once_per_received_transition():
    requested = Document(kind="document", title="ID", status="requested")
    received = requested.model_copy(update={"status": "received"})
    renamed = received.model_copy(update={"title": "Identity document"})
    verified = received.model_copy(update={"status": "verified"})

    reminder = action_reminder(record(requested, received, renamed))
    assert reminder.kind == "document_verification"
    assert reminder.occurrence == 2 and reminder.scheduled_for == DUE + timedelta(minutes=1)
    assert action_reminder(record(requested, received, verified)) is None
    assert action_reminder(record(requested, received, verified, received)).occurrence == 4
