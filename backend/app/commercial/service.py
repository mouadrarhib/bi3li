from collections.abc import Iterable
from datetime import UTC, datetime, time, timedelta
from itertools import batched, groupby
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.assistance.schemas import AssistanceReason
from app.commercial import queries
from app.commercial.models import PROJECTION_FORMAT, QUEUE_MIN_FORMAT
from app.commercial.pagination import decode_position, encode_position, queue_scope
from app.commercial.projection import ModelCatalog, ProjectFacts, build_fiche_facts
from app.commercial.queue_query import QUEUE
from app.commercial.schemas import (
    TIMEZONE,
    ActionCounts,
    ActionFilters,
    ActionPage,
    CallbackPermission,
    CommercialAction,
    Priority,
)
from app.customer_intelligence.queries import load_fiche_entries

_CASABLANCA = ZoneInfo(TIMEZONE)
_PRIORITIES = tuple(Priority)


def next_midnight(as_of: datetime) -> datetime:
    local_date = as_of.astimezone(_CASABLANCA).date()
    return datetime.combine(local_date + timedelta(days=1), time.min, _CASABLANCA).astimezone(UTC)


def callback_access(permission: bool | None) -> CallbackPermission:
    if permission is True:
        return CallbackPermission(status="allowed", blocked=False, reason=None)
    if permission is False:
        return CallbackPermission(status="refused", blocked=True, reason="permission_refused")
    return CallbackPermission(status="unknown", blocked=True, reason="permission_missing")


def _fallback(db: Session, user_id: UUID, filters: ActionFilters, use_projections: bool) -> dict:
    if use_projections and not queries.needs_fallback(
        db, user_id, filters, minimum_format=QUEUE_MIN_FORMAT,
    ):
        return {}
    return replay_facts(db, user_id, queries.replay_candidates(
        db, user_id, filters, stale_only=use_projections,
    ))


def replay_facts(db: Session, user_id: UUID, candidates: Iterable[UUID]) -> dict:
    result = {}
    for batch in batched(candidates, 200):
        entries = load_fiche_entries(db, user_id=user_id, conversation_ids=batch)
        by_conversation = {
            key: list(group) for key, group in groupby(entries, key=lambda row: row.conversation_id)
        }
        for conversation_id in batch:
            result[str(conversation_id)] = build_fiche_facts(
                conversation_id, by_conversation.get(conversation_id, ()),
            ).model_dump(mode="json")
    return result


def _action(row: dict, catalog: ModelCatalog) -> CommercialAction:
    triggers = row["triggers"] or []
    project = (
        ProjectFacts.model_validate(row["project"]).context(catalog) if row["project"] else None
    )
    return CommercialAction.model_validate({
        **row, "action_type": row["type"], "project": project,
        "priority": _PRIORITIES[row["rank"]],
        "assistance_reasons": sorted({AssistanceReason(item["reason"]) for item in triggers}),
        "callback_permission": (
            callback_access(row["callback_allowed"]) if row["type"] == "callback" else None
        ),
        "navigation": {
            "path": f"/conversations/{row['conversation_id']}",
            "control": row["control"], "record_id": row["record_id"], "revision": row["revision"],
            "message_id": triggers[-1]["message_id"] if triggers else row["message_id"],
        },
    })


def read_actions(
    sessions: sessionmaker[Session], *, user_id: UUID, filters: ActionFilters,
    use_projections: bool = True,
) -> ActionPage:
    """Combine valid projections with exact replay in the same PostgreSQL snapshot."""
    scope = queue_scope(user_id, filters)
    position = decode_position(filters.cursor, scope).key() if filters.cursor else (None, None, None)
    with sessions.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        as_of = db.execute(select(func.transaction_timestamp())).scalar_one()
        # Filter catalog-dependent rows in SQL, using the same live catalog as response hydration.
        catalog = ModelCatalog(queries.owner_models(db, user_id)) if filters.model_id else None
        fallback = (
            {} if catalog is not None and filters.model_id not in catalog.ids
            else _fallback(db, user_id, filters, use_projections)
        )
        result = db.execute(QUEUE, {
            "owner": user_id, "account": filters.account_id, "label": filters.label_id,
            "use_projections": use_projections, "format": PROJECTION_FORMAT, "fallback": fallback,
            "min_format": QUEUE_MIN_FORMAT,
            "model": str(filters.model_id) if filters.model_id else None,
            "stage": filters.sales_stage, "as_of": as_of, "tomorrow": next_midnight(as_of),
            "action_type": filters.action_type,
            "cursor_rank": position[0], "cursor_time": position[1], "cursor_id": position[2],
            "page_size": filters.limit + 1,
            "catalog_ids": dict.fromkeys(map(str, catalog.ids), True) if catalog else {},
            "catalog_names": (
                {key: str(value) for key, value in catalog.by_name.items()} if catalog else {}
            ),
        }).one()
        rows = result.items or []
        if catalog is None:
            catalog = ModelCatalog(
                queries.owner_models(db, user_id) if any(row["project"] for row in rows) else (),
            )
    items = [_action(row, catalog) for row in rows[:filters.limit]]
    counts = ActionCounts(
        total=result.total, customers=result.customers, conversations=result.conversations,
        blocked_callbacks=result.blocked_callbacks,
        by_priority={
            priority: (result.by_rank or {}).get(str(rank), 0)
            for rank, priority in enumerate(_PRIORITIES)
        },
        by_type=result.by_type or {},
    )
    return ActionPage(
        as_of=as_of, items=items, counts=counts,
        next_cursor=encode_position(items[-1], scope) if len(rows) > filters.limit else None,
    )
