from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.ai_admin.models import AIAccountPolicy, AIAttempt
from app.ai_admin.queries import current_price, database_time, period_spend, policy
from app.ai_admin.schemas import (
    Account,
    AdminSnapshot,
    BudgetStatus,
    ExtractionIncident,
    Price,
    UsageBucket,
    UsageTotals,
)
from app.ai_admin.service import RESERVATION_AGE, periods
from app.auth.models import User
from app.core.config import DeepSeekSettings
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.outcomes import processing_outcome


def budget(limit: int | None, booked: int) -> BudgetStatus:
    if limit is None:
        return BudgetStatus(limit=None, booked=booked, remaining=None, alert=None)
    alert = 100 if booked >= limit else 90 if booked * 100 >= limit * 90 else 70 if booked * 100 >= limit * 70 else None
    return BudgetStatus(limit=limit, booked=booked, remaining=max(0, limit - booked), alert=alert)


def _usage_columns():
    reserved = AIAttempt.reserved > 0
    return (
        func.coalesce(func.sum(AIAttempt.booked), 0).label("planned_or_booked"),
        func.coalesce(func.sum(AIAttempt.estimated_cost), 0).label("estimated"),
        func.count().filter(reserved).label("attempts"),
        func.count().filter(
            reserved, AIAttempt.prompt_tokens.is_(None), AIAttempt.completion_tokens.is_(None),
        ).label("unknown_usage"),
        func.count().filter(reserved, AIAttempt.estimated_cost.is_(None)).label("incomplete_cost"),
        func.coalesce(func.sum(AIAttempt.prompt_tokens), 0).label("prompt_tokens"),
        func.coalesce(func.sum(AIAttempt.completion_tokens), 0).label("completion_tokens"),
    )


def _history(db: Session, unit: str, since: datetime) -> list[UsageBucket]:
    bucket = func.date_trunc(unit, func.timezone("UTC", AIAttempt.started_at))
    rows = db.execute(
        select(bucket.label("date"), *_usage_columns()).where(AIAttempt.started_at >= since)
        .group_by(bucket).order_by(bucket.desc())
    ).mappings()
    return [UsageBucket(label=str(row["date"].date()), **row) for row in rows]


def snapshot(db: Session, settings: DeepSeekSettings | None) -> AdminSnapshot:
    now = database_time(db)
    day, month = periods(now)
    gate = policy(db)
    daily, monthly = period_spend(db, day, month, owner=None)
    accounts = []
    spending = {
        row.owner_id: row
        for row in db.execute(
            select(
                AIAttempt.owner_id,
                func.coalesce(func.sum(AIAttempt.booked).filter(AIAttempt.started_at >= day), 0).label("daily"),
                func.coalesce(func.sum(AIAttempt.booked).filter(AIAttempt.started_at >= month), 0).label("monthly"),
                func.coalesce(func.sum(AIAttempt.estimated_cost), 0).label("estimated"),
            ).group_by(AIAttempt.owner_id)
        )
    }
    for user, override in db.execute(
        select(User, AIAccountPolicy).outerjoin(AIAccountPolicy, AIAccountPolicy.owner_id == User.id)
        .order_by(User.email)
    ):
        use = spending.get(user.id)
        accounts.append(Account(
            id=user.id, name=user.full_name, email=user.email, paused=override.paused if override else False,
            daily=budget(override.daily_limit if override else None, use.daily if use else 0),
            monthly=budget(override.monthly_limit if override else None, use.monthly if use else 0),
            estimated=use.estimated if use else 0,
        ))
    outcomes = case(
        ((AIAttempt.outcome == "reserved") & (AIAttempt.started_at < now - RESERVATION_AGE), "interrupted"),
        else_=AIAttempt.outcome,
    )
    featured = db.execute(
        select(AIAttempt.feature.label("label"), *_usage_columns()).group_by(AIAttempt.feature)
        .order_by(AIAttempt.feature)
    ).mappings()
    model = settings.model if settings else None
    price = current_price(db, model) if model else None
    latency = db.scalar(select(func.avg(AIAttempt.latency_ms)))
    year = month.year if month.month == 12 else month.year - 1
    first_month = month.replace(year=year, month=month.month % 12 + 1)
    incidents = db.execute(
        select(
            IntelligenceEntry.created_at, IntelligenceEntry.conversation_id,
            IntelligenceEntry.message_id, IntelligenceEntry.operation_count, IntelligenceEntry.issues,
        )
        .where(IntelligenceEntry.message_id.is_not(None), func.cardinality(IntelligenceEntry.issues) > 0)
        .order_by(IntelligenceEntry.created_at.desc(), IntelligenceEntry.position.desc())
        .limit(20)
    )
    return AdminSnapshot(
        enabled=gate.enabled, provider_enabled=bool(settings and settings.enabled),
        provider_model=model, price=Price.model_validate(price) if price else None,
        total=UsageTotals.model_validate(db.execute(select(*_usage_columns())).mappings().one()),
        daily_budget=budget(gate.daily_limit, daily), monthly_budget=budget(gate.monthly_limit, monthly),
        accounts=accounts, features=[UsageBucket.model_validate(row) for row in featured],
        daily=_history(db, "day", day - timedelta(days=29)), monthly=_history(db, "month", first_month),
        outcomes=dict(db.execute(select(outcomes, func.count()).group_by(outcomes)).all()),
        extraction_incidents=[
            ExtractionIncident(
                occurred_at=created, conversation_id=conversation, message_id=message,
                outcome=processing_outcome(issues, count), issue_codes=issues,
            )
            for created, conversation, message, count, issues in incidents
        ],
        mean_latency_ms=round(latency) if latency is not None else None,
    )
