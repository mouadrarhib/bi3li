from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai_admin.models import AIAttempt, AIPolicy, AIPrice


def database_time(db: Session) -> datetime:
    return db.execute(select(func.clock_timestamp())).scalar_one()


def policy(db: Session, *, lock: bool = False) -> AIPolicy:
    # A single gate gives every reservation, settlement and policy update the same lock order.
    statement = select(AIPolicy).where(AIPolicy.id == 1)
    return db.execute(statement.with_for_update() if lock else statement).scalar_one()


def current_price(db: Session, model: str) -> AIPrice | None:
    return db.scalar(select(AIPrice).where(AIPrice.model == model).order_by(AIPrice.id.desc()).limit(1))


def period_spend(db: Session, day: datetime, month: datetime, *, owner: UUID | None) -> tuple[int, int]:
    statement = select(
        func.coalesce(func.sum(AIAttempt.booked).filter(AIAttempt.started_at >= day), 0),
        func.coalesce(func.sum(AIAttempt.booked), 0),
    ).where(AIAttempt.started_at >= month)
    if owner is not None:
        statement = statement.where(AIAttempt.owner_id == owner)
    daily, monthly = db.execute(statement).one()
    return int(daily), int(monthly)
