from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Exists, Row, Select, and_, case, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from app.assistance.models import AssistanceTrigger, ConversationAssistance
from app.conversations.models import Conversation, Message

ASSISTANCE_CHANNEL = "bi3li_assistance"


def notify_assistance(db: Session, state: ConversationAssistance) -> None:
    payload = f"{state.user_id}:{state.conversation_id}:{state.revision}"
    db.execute(select(func.pg_notify(ASSISTANCE_CHANNEL, payload)))


def inbox_version(
    db: Session, *, user_id: UUID, conversation_id: UUID, lock: bool = False
) -> int | None:
    statement = select(Conversation.read_version).where(
        Conversation.user_id == user_id, Conversation.id == conversation_id
    )
    if lock:
        statement = statement.with_for_update(key_share=True)
    return db.scalar(statement)


def unanswered_sources(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    message_ids: set[UUID],
    latest: bool,
) -> set[UUID]:
    newer = aliased(Message)
    newer_outbound = and_(newer.direction == "outbound", newer.status != "failed")
    newer_activity = select(newer.id).where(
        newer.user_id == Message.user_id,
        newer.conversation_id == Message.conversation_id,
        tuple_(newer.message_timestamp, newer.id) > tuple_(Message.message_timestamp, Message.id),
        or_(newer_outbound, newer.direction == "inbound") if latest else newer_outbound,
    )
    statement = select(Message.id).where(
        Message.user_id == user_id,
        Message.conversation_id == conversation_id,
        Message.id.in_(message_ids),
        Message.direction == "inbound",
        ~newer_activity.exists(),
    )
    return set(db.scalars(statement))


def previous_triggers(
    db: Session, *, user_id: UUID, conversation_id: UUID, message_ids: set[UUID]
) -> Sequence[Row[tuple[UUID, str, int]]]:
    return db.execute(
        select(
            AssistanceTrigger.message_id, AssistanceTrigger.reason, AssistanceTrigger.revision
        ).where(
            AssistanceTrigger.user_id == user_id,
            AssistanceTrigger.conversation_id == conversation_id,
            AssistanceTrigger.message_id.in_(message_ids),
        )
    ).all()


def active_assistance() -> Exists:
    return (
        select(ConversationAssistance.conversation_id)
        .where(
            ConversationAssistance.user_id == Conversation.user_id,
            ConversationAssistance.conversation_id == Conversation.id,
            ConversationAssistance.resolved_at.is_(None),
        )
        .exists()
    )


def assistance_counts(user_id: UUID, account_id: UUID | None) -> Select[tuple[int]]:
    statement = (
        select(func.count(func.distinct(Conversation.contact_id)))
        .join(
            ConversationAssistance,
            and_(
                ConversationAssistance.user_id == Conversation.user_id,
                ConversationAssistance.conversation_id == Conversation.id,
            ),
        )
        .where(Conversation.user_id == user_id, ConversationAssistance.resolved_at.is_(None))
    )
    if account_id is not None:
        statement = statement.where(Conversation.whatsapp_account_id == account_id)
    return statement


def episode_triggers(
    user_id: UUID | InstrumentedAttribute[UUID],
    conversation_id: UUID | InstrumentedAttribute[UUID],
    opened_revision: int | InstrumentedAttribute[int],
) -> Select[tuple[list[dict[str, object]]]]:
    trigger = func.jsonb_build_object(
        "message_id",
        AssistanceTrigger.message_id,
        "reason",
        AssistanceTrigger.reason,
        "revision",
        AssistanceTrigger.revision,
        "created_at",
        AssistanceTrigger.created_at,
    )
    return select(
        func.jsonb_agg(
            aggregate_order_by(
                trigger,
                AssistanceTrigger.revision,
                AssistanceTrigger.message_id,
                AssistanceTrigger.reason,
            ),
            type_=JSONB,
        )
    ).where(
        AssistanceTrigger.user_id == user_id,
        AssistanceTrigger.conversation_id == conversation_id,
        AssistanceTrigger.revision >= opened_revision,
    )


def assistance_summary() -> ColumnElement[dict[str, object] | None]:
    state = ConversationAssistance
    triggers = (
        episode_triggers(state.user_id, state.conversation_id, state.opened_revision)
        .correlate(state)
        .scalar_subquery()
    )
    return case(
        (
            state.revision.is_not(None),
            func.jsonb_build_object(
                "status",
                case((state.resolved_at.is_(None), "active"), else_="resolved"),
                "revision",
                state.revision,
                "opened_at",
                state.opened_at,
                "resolved_at",
                state.resolved_at,
                "resolved_by",
                state.resolved_by,
                "triggers",
                triggers,
                type_=JSONB,
            ),
        )
    )
