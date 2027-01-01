from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Uuid, and_, column, delete, func, literal, or_, select, update, values
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth.models import User, UserSession
from app.commercial.models import CommercialProjection
from app.conversations.models import Message
from app.notifications.models import CommercialNotification
from app.notifications.push_models import PushDelivery, PushSubscription
from app.notifications.push_schemas import DeviceSubscription, PushLookup, PushTarget
from app.notifications.queries import REMINDER_FORMAT

PUSH_TTL = timedelta(minutes=5)
HISTORY_TTL = timedelta(hours=24)


def _device_scope(session: UserSession, endpoint: str):
    return (
        PushSubscription.user_id == session.user_id,
        PushSubscription.session_id == session.id,
        PushSubscription.endpoint == endpoint,
    )


def _not_expired():
    return or_(PushSubscription.expires_at.is_(None),
               PushSubscription.expires_at > func.statement_timestamp())


def device_enabled(db: Session, session: UserSession, endpoint: str | None) -> bool:
    return endpoint is not None and bool(db.scalar(select(
        select(PushSubscription.id).where(*_device_scope(session, endpoint), _not_expired()).exists()
    )))


def subscribe(db: Session, session: UserSession, device: DeviceSubscription) -> bool:
    if not device_enabled(db, session, device.endpoint):
        count = db.scalar(select(func.count()).select_from(PushSubscription).where(
            PushSubscription.user_id == session.user_id, PushSubscription.session_id == session.id,
            _not_expired(),
        ))
        if count is not None and count >= 8:
            return False
    statement = insert(PushSubscription).values(
        user_id=session.user_id, session_id=session.id, endpoint=device.endpoint,
        auth=device.auth, p256dh=device.p256dh, expires_at=device.expires_at,
    )
    # Never transfer a browser endpoint to another account or session.
    return db.scalar(statement.on_conflict_do_update(
        index_elements=[PushSubscription.endpoint],
        set_={"expires_at": statement.excluded.expires_at},
        where=and_(*_device_scope(session, device.endpoint),
                   PushSubscription.p256dh == device.p256dh, PushSubscription.auth == device.auth),
    ).returning(PushSubscription.id)) is not None


def unsubscribe(db: Session, session: UserSession, endpoint: str) -> None:
    db.execute(delete(PushSubscription).where(*_device_scope(session, endpoint)))


def queue_incoming(db: Session, events: list[tuple[UUID, UUID, UUID]]) -> None:
    if not events:
        return
    incoming = values(column("owner", Uuid), column("conversation", Uuid), column("message", Uuid),
                      name="incoming_events").data(events)
    recipients = select(
        incoming.c.owner, PushSubscription.id, incoming.c.conversation, incoming.c.message,
        literal("incoming_message"),
    ).join_from(incoming, PushSubscription, PushSubscription.user_id == incoming.c.owner).where(
        _not_expired()
    ).with_for_update(read=True, key_share=True, of=PushSubscription)
    db.execute(insert(PushDelivery).from_select(
        ["user_id", "subscription_id", "conversation_id", "source_id", "kind"], recipients,
    ).on_conflict_do_nothing(constraint="uq_push_delivery_source"))


def claim_delivery(db: Session, now: datetime) -> UUID | None:
    due = select(PushDelivery.id).where(
        PushDelivery.claimed_at.is_(None), PushDelivery.created_at > now - PUSH_TTL,
    ).order_by(PushDelivery.created_at, PushDelivery.id).limit(1).with_for_update(skip_locked=True)
    return db.scalar(update(PushDelivery).where(PushDelivery.id == due.scalar_subquery()).values(
        claimed_at=now,
    ).returning(PushDelivery.id))


def _active_session(now: datetime, idle_seconds: int):
    return and_(
        User.is_active, UserSession.revoked_at.is_(None), UserSession.expires_at > now,
        UserSession.last_activity_at > now - timedelta(seconds=idle_seconds),
    )


def _delivery_device():
    return (
        PushSubscription.user_id == PushDelivery.user_id,
        PushSubscription.id == PushDelivery.subscription_id,
    )


def _notice_scope():
    return (
        CommercialNotification.user_id == PushDelivery.user_id,
        CommercialNotification.conversation_id == PushDelivery.conversation_id,
        CommercialNotification.id == PushDelivery.source_id,
        CommercialNotification.kind == PushDelivery.kind,
    )


def _message_exists():
    return select(Message.id).where(
        Message.user_id == PushDelivery.user_id, Message.conversation_id == PushDelivery.conversation_id,
        Message.id == PushDelivery.source_id, Message.direction == "inbound",
    ).exists()


def authorized_delivery(db: Session, delivery_id: UUID, now: datetime, idle_seconds: int):
    # Take locks in the same order as opt-out and logout, before making the outbound request.
    session_id = select(PushSubscription.session_id).join(
        PushDelivery, and_(*_delivery_device()),
    ).where(PushDelivery.id == delivery_id)
    if db.scalar(select(UserSession.id).where(
        UserSession.id == session_id.scalar_subquery(),
    ).with_for_update(read=True)) is None:
        return None
    current_projection = select(CommercialProjection.conversation_id).where(
        CommercialProjection.user_id == CommercialNotification.user_id,
        CommercialProjection.conversation_id == CommercialNotification.conversation_id,
        CommercialProjection.format >= REMINDER_FORMAT,
        CommercialProjection.built_generation == CommercialProjection.generation,
    ).exists()
    current_notice = select(CommercialNotification.id).where(
        *_notice_scope(), CommercialNotification.active, CommercialNotification.read_at.is_(None),
        or_(CommercialNotification.kind == "assistance", current_projection),
    ).exists()
    return db.execute(select(PushDelivery, PushSubscription).join(
        PushSubscription, and_(*_delivery_device()),
    ).join(UserSession, and_(
        UserSession.user_id == PushSubscription.user_id, UserSession.id == PushSubscription.session_id,
    )).join(User, User.id == UserSession.user_id).where(
        PushDelivery.id == delivery_id, PushDelivery.created_at > now - PUSH_TTL,
        _active_session(now, idle_seconds), _not_expired(), or_(
            and_(PushDelivery.kind == "incoming_message", _message_exists()), current_notice,
        ),
    ).with_for_update(key_share=True, of=PushSubscription)).one_or_none()


def resolve(db: Session, session: UserSession, lookup: PushLookup) -> PushTarget | None:
    row = db.execute(select(
        PushDelivery.kind, PushDelivery.conversation_id, CommercialNotification.record_id,
    ).join(PushSubscription, and_(*_delivery_device())).outerjoin(
        CommercialNotification, and_(*_notice_scope()),
    ).where(
        *_device_scope(session, lookup.endpoint), _not_expired(),
        PushDelivery.id == lookup.id, PushDelivery.claimed_at.is_not(None),
        PushDelivery.created_at > func.statement_timestamp() - HISTORY_TTL,
        or_(and_(PushDelivery.kind == "incoming_message", _message_exists()),
            CommercialNotification.id.is_not(None)),
    )).mappings().one_or_none()
    return PushTarget.model_validate(row) if row is not None else None


def prune(db: Session, now: datetime, idle_seconds: int) -> None:
    active_sessions = select(UserSession.id).join(User, User.id == UserSession.user_id).where(
        _active_session(now, idle_seconds),
    )
    expired_devices = select(PushSubscription.id).where(or_(
        PushSubscription.expires_at <= now, PushSubscription.session_id.not_in(active_sessions),
    )).limit(100).with_for_update(skip_locked=True)
    db.execute(delete(PushSubscription).where(PushSubscription.id.in_(expired_devices)))
    expired_deliveries = select(PushDelivery.id).where(
        PushDelivery.created_at <= now - HISTORY_TTL,
    ).order_by(PushDelivery.created_at).limit(500).with_for_update(skip_locked=True)
    db.execute(delete(PushDelivery).where(PushDelivery.id.in_(expired_deliveries)))
