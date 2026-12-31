from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.conversations.models import Message
from app.operations.models import RecoveryHold, SendReview

UNKNOWN_AFTER = timedelta(minutes=2)
UNCONFIRMED_STATUSES = ("pending", "sent")


def unknown_sends(*, all_pending: bool):
    stmt = select(Message, SendReview).outerjoin(SendReview, SendReview.message_id == Message.id)
    stmt = stmt.where(Message.direction == "outbound", Message.status.in_(UNCONFIRMED_STATUSES))
    if not all_pending:
        stmt = stmt.where(Message.created_at <= datetime.now(UTC) - UNKNOWN_AFTER)
    return stmt


def unreviewed_count(db: Session, *, all_pending: bool) -> int:
    stmt = unknown_sends(all_pending=all_pending).where(SendReview.message_id.is_(None))
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def active_hold(db: Session, *, lock: bool = False, shared: bool = False) -> RecoveryHold | None:
    stmt = select(RecoveryHold).where(RecoveryHold.id == 1)
    if lock:
        stmt = stmt.with_for_update(read=shared)
    return db.scalar(stmt)


def unconfirmed_message(db: Session, message_id: UUID) -> Message | None:
    return db.scalar(select(Message).where(
        Message.id == message_id, Message.direction == "outbound",
        Message.status.in_(UNCONFIRMED_STATUSES),
    ).with_for_update())
