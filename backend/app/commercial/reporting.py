import base64
import binascii
import re
from datetime import UTC, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.commercial import queries
from app.commercial.models import PROJECTION_FORMAT, REPORTING_MIN_FORMAT
from app.commercial.projection import ModelCatalog
from app.commercial.reporting_queries import DRILLDOWN, SUMMARY
from app.commercial.reporting_schemas import (
    BUCKETS,
    ActivityCounts,
    CommercialSummary,
    CurrentCounts,
    DrilldownFilters,
    DrilldownItem,
    DrilldownPage,
    Metric,
    ReportingWindow,
    VehicleInterest,
)
from app.commercial.schemas import TIMEZONE, PeriodScope
from app.commercial.service import replay_facts
from app.conversations.pagination import InvalidCursor, cursor_scope

_CASABLANCA = ZoneInfo(TIMEZONE)
_PRESET_DAYS = {"today": 1, "last_7_days": 7, "last_30_days": 30}


def reporting_window(filters: PeriodScope, as_of: datetime) -> ReportingWindow:
    today = as_of.astimezone(_CASABLANCA).date()
    if filters.start_date is not None and filters.end_date is not None:
        start, end = filters.start_date, filters.end_date
    elif filters.period == "yesterday":
        start = end = today - timedelta(days=1)
    else:
        end = today
        start = today - timedelta(days=_PRESET_DAYS[filters.period or "last_7_days"] - 1)
    first = datetime.combine(start, time.min, _CASABLANCA).astimezone(UTC)
    last = as_of if end >= today else datetime.combine(
        end + timedelta(days=1), time.min, _CASABLANCA,
    ).astimezone(UTC)
    return ReportingWindow(start_date=start, end_date=end, from_at=first, until=last)


def _snapshot_clock(db: Session, filters: PeriodScope) -> tuple[datetime, ReportingWindow]:
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    now = db.execute(select(func.transaction_timestamp())).scalar_one()
    return now, reporting_window(filters, now)


def _query_parameters(
    db: Session, user_id: UUID, filters: PeriodScope, now: datetime,
    window: ReportingWindow, use_projections: bool,
) -> dict:
    catalog = ModelCatalog(queries.owner_models(db, user_id))
    fallback = {}
    if (filters.model_id is None or filters.model_id in catalog.ids) and (
        not use_projections or queries.needs_fallback(
            db, user_id, filters, minimum_format=REPORTING_MIN_FORMAT,
        )
    ):
        fallback = replay_facts(db, user_id, queries.reporting_candidates(
            db, user_id, filters, stale_only=use_projections,
        ))
    return {
        "owner": user_id, "use_projections": use_projections, "format": PROJECTION_FORMAT,
        "min_format": REPORTING_MIN_FORMAT,
        "fallback": fallback, "account": filters.account_id, "label": filters.label_id,
        "model": str(filters.model_id) if filters.model_id else None, "stage": filters.sales_stage,
        "as_of": now, "start_at": window.from_at, "until": window.until,
        "catalog_ids": dict.fromkeys(map(str, catalog.ids), True),
        "catalog_names": {key: str(value) for key, value in catalog.by_name.items()},
    }


def read_summary(
    sessions: sessionmaker[Session], *, user_id: UUID, filters: PeriodScope,
    use_projections: bool = True,
) -> CommercialSummary:
    with sessions.begin() as db:
        now, window = _snapshot_clock(db, filters)
        parameters = _query_parameters(db, user_id, filters, now, window, use_projections)
        rows = db.execute(SUMMARY, parameters).all()
    counts = {row.metric: row.count for row in rows if row.bucket is None}
    dimensions = {metric: dict.fromkeys(buckets, 0) for metric, buckets in BUCKETS.items()}
    vehicles = []
    for row in rows:
        if row.metric == "vehicle_interests":
            vehicles.append(VehicleInterest(bucket=row.bucket, label=row.label, count=row.count))
        elif row.metric in dimensions:
            dimensions[row.metric][row.bucket] = row.count
    activity = ActivityCounts(
        new_customers=counts.get("new_customers", 0),
        active_conversations=counts.get("active_conversations", 0),
        outcomes=dimensions["outcomes"],
    )
    current = CurrentCounts(
        **{key: counts.get(key, 0) for key in CurrentCounts.model_fields
           if key not in dimensions and key != "vehicle_interests"},
        documents=dimensions["documents"], payment_methods=dimensions["payment_methods"],
        sales_stages=dimensions["sales_stages"], vehicle_interests=sorted(
            vehicles, key=lambda item: (-item.count, item.label or "", item.bucket),
        ),
    )
    return CommercialSummary(as_of=now, window=window, activity=activity, current=current)


class _Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str
    id: str = Field(min_length=1, max_length=150)


def _position(token: str, scope: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
        raise InvalidCursor
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        position = _Position.model_validate_json(raw)
    except (binascii.Error, ValidationError):
        raise InvalidCursor from None
    if position.scope != scope:
        raise InvalidCursor
    return position.id


def read_drilldown(
    sessions: sessionmaker[Session], *, user_id: UUID, filters: DrilldownFilters, metric: Metric,
    use_projections: bool = True,
) -> DrilldownPage:
    with sessions.begin() as db:
        now, window = _snapshot_clock(db, filters)
        scope = cursor_scope(
            "commercial/reporting/v1", user_id, metric, filters.bucket, filters.account_id,
            filters.label_id, filters.model_id, filters.sales_stage, window.start_date.isoformat(),
            window.end_date.isoformat(),
        )
        after = _position(filters.cursor, scope) if filters.cursor else None
        parameters = _query_parameters(db, user_id, filters, now, window, use_projections)
        result = db.execute(DRILLDOWN, {
            **parameters, "metric": metric, "bucket": filters.bucket, "after": after,
            "limit": filters.limit + 1,
        }).one()
    rows = result.items or []
    items = [DrilldownItem.model_validate(row) for row in rows[:filters.limit]]
    cursor = None
    if len(rows) > filters.limit:
        cursor = base64.urlsafe_b64encode(
            _Position(scope=scope, id=items[-1].id).model_dump_json().encode(),
        ).decode().rstrip("=")
    return DrilldownPage(
        as_of=now, window=window, metric=metric, bucket=filters.bucket,
        total=result.total, items=items, next_cursor=cursor,
    )
