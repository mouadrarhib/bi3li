from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from app.assistance.models import ConversationAssistance
from app.commercial.models import (
    PROJECTION_FORMAT,
    QUEUE_MIN_FORMAT,
    REPORTING_MIN_FORMAT,
    CommercialProjection,
)
from app.commercial.schemas import CommercialScope
from app.conversations.models import Conversation
from app.customer_intelligence.models import IntelligenceEntry, IntelligenceOperation
from app.labels.queries import has_contact_label
from app.resource_library.models import VehicleModel


def _scoped_conversations(user_id: UUID, filters: CommercialScope) -> Select[tuple[UUID]]:
    statement = select(Conversation.id).where(Conversation.user_id == user_id)
    if filters.account_id is not None:
        statement = statement.where(Conversation.whatsapp_account_id == filters.account_id)
    if filters.label_id is not None:
        statement = statement.where(has_contact_label(filters.label_id))
    return statement


def _stale_conversations(
    statement: Select[tuple[UUID]], minimum_format: int,
) -> Select[tuple[UUID]]:
    projection = CommercialProjection
    # Join the unique row by identity first. Applying the version predicates inside a
    # NOT EXISTS can make PostgreSQL repeatedly scan the complete set of valid rows.
    return statement.outerjoin(projection, and_(
        projection.user_id == Conversation.user_id,
        projection.conversation_id == Conversation.id,
    )).where(or_(
        projection.built_generation.is_distinct_from(projection.generation),
        projection.format.is_(None),
        ~projection.format.between(minimum_format, PROJECTION_FORMAT),
    ))


def needs_fallback(
    db: Session, user_id: UUID, filters: CommercialScope, *, minimum_format: int = PROJECTION_FORMAT,
) -> bool:
    missing = _stale_conversations(_scoped_conversations(user_id, filters), minimum_format)
    return db.execute(select(missing.exists())).scalar_one()


def replay_candidates(
    db: Session, user_id: UUID, filters: CommercialScope, *, stale_only: bool,
) -> list[UUID]:
    """Find conversations whose fiche can affect this queue; assistance itself is read live."""
    scoped = _scoped_conversations(user_id, filters)
    if stale_only:
        scoped = _stale_conversations(scoped, QUEUE_MIN_FORMAT)
    replay_scope = scoped.cte("commercial_replay_scope")
    scope_ids = select(replay_scope.c.id)
    receipt = IntelligenceEntry
    record_id = receipt.manual_edit["id"].astext
    latest_records = (
        select(
            receipt.conversation_id, receipt.manual_edit["entry"]["status"].astext.label("status")
        )
        .where(
            receipt.user_id == user_id,
            receipt.conversation_id.in_(scope_ids),
            receipt.manual_edit["kind"].astext == "sales_entry",
        )
        .distinct(receipt.conversation_id, record_id)
        .order_by(receipt.conversation_id, record_id, receipt.position.desc())
        .subquery()
    )
    manual_work = (
        select(latest_records.c.conversation_id)
        .where(latest_records.c.status.in_(("pending", "scheduled", "requested", "received")))
        .distinct()
        .subquery()
    )
    operation = IntelligenceOperation
    quote_evidence = (
        select(operation.conversation_id)
        .where(
            operation.user_id == user_id,
            operation.conversation_id.in_(scope_ids),
            operation.payload["event"]["kind"].astext == "quotation_request",
        )
        .distinct()
        .subquery()
    )
    conditions = [
        replay_scope.c.id.in_(select(manual_work.c.conversation_id)),
        replay_scope.c.id.in_(select(quote_evidence.c.conversation_id)),
    ]
    statement = scope_ids
    if filters.model_id is not None or filters.sales_stage is not None:
        # Both filters require a project. A creation receipt is necessary, never sufficient:
        # the deterministic projection can still remove it or reject its fields.
        projects = select(operation.conversation_id).where(
            operation.user_id == user_id,
            operation.conversation_id.in_(scope_ids),
            operation.payload["operation"].astext == "create_opportunity",
        )
        statement = statement.where(replay_scope.c.id.in_(projects))
        conditions.append(
            select(ConversationAssistance.conversation_id).where(and_(
                ConversationAssistance.user_id == user_id,
                ConversationAssistance.conversation_id == replay_scope.c.id,
                ConversationAssistance.resolved_at.is_(None),
            )).exists()
        )
    return list(db.scalars(statement.where(or_(*conditions))))


def reporting_candidates(
    db: Session, user_id: UUID, filters: CommercialScope, *, stale_only: bool,
) -> list[UUID]:
    scoped = _scoped_conversations(user_id, filters)
    if stale_only:
        scoped = _stale_conversations(scoped, REPORTING_MIN_FORMAT)
    entries = select(IntelligenceEntry.conversation_id).where(
        IntelligenceEntry.user_id == user_id, IntelligenceEntry.conversation_id == Conversation.id,
    )
    return list(db.scalars(scoped.where(entries.exists())))


def owner_models(db: Session, user_id: UUID) -> list[VehicleModel]:
    return list(db.scalars(select(VehicleModel).where(VehicleModel.user_id == user_id)))
