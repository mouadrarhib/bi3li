from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, case, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.assistance.queries import active_assistance
from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.conversations.queries import CUSTOMER_SERVICE_WINDOW, get_outgoing_target
from app.customer_intelligence.models import IntelligenceEntry
from app.reply_suggestions.models import AutomaticSendActivity, ReplyPreparation
from app.reply_suggestions.queries import _unanswered
from app.reply_suggestions.schemas import AutomaticSendEntry, AutomaticSendingStatus
from app.transcription.models import MessageTranscription
from app.whatsapp.automatic_target import (
    AutomaticSettings,
    GoWAAutomaticTarget,
    gowa_automatic_target,
    production_recipient,
)
from app.whatsapp.queries import get_whatsapp_account

Activity = AutomaticSendActivity


def activation(
    db: Session, user_id: UUID, settings: AutomaticSettings, *, lock: bool = False
) -> datetime | None:
    if settings.automatic_recipient is None and not isinstance(settings, GoWAAutomaticTarget):
        return None
    statement = select(User.auto_send_started_at).where(
        User.id == user_id,
        User.is_active,
        User.auto_prepare_replies,
        User.auto_send_recipient == settings.automatic_recipient,
        User.auto_send_gowa_account_id == (
            settings.account_id if isinstance(settings, GoWAAutomaticTarget) else None
        ),
    )
    return db.scalar(statement.with_for_update(read=True) if lock else statement)


def matches_automatic_target(
    db: Session, user_id: UUID, conversation_id: UUID, settings: AutomaticSettings
) -> bool:
    target = get_outgoing_target(db, user_id=user_id, conversation_id=conversation_id)
    if target is None:
        return False
    account, contact = target
    if isinstance(settings, GoWAAutomaticTarget):
        if settings.production:
            return (
                gowa_automatic_target(account, production=True) == settings
                and production_recipient(db, account, contact) is not None
                and bool(db.scalar(select(Conversation.id).where(
                    Conversation.user_id == user_id,
                    Conversation.id == conversation_id,
                    Conversation.status == "open",
                    ~active_assistance(),
                )))
            )
        return gowa_automatic_target(account) == settings and contact.phone_number == settings.automatic_recipient
    return (
        settings.automatic_recipient is not None
        and contact.whatsapp_id == settings.automatic_recipient
        and account.is_active
        and account.provider != "gowa"
        and account.waba_id == settings.waba_id
        and account.phone_number_id == settings.phone_number_id
    )


def owned_gowa_target(
    db: Session, user_id: UUID, account_id: UUID, *, production: bool = False,
) -> GoWAAutomaticTarget | None:
    account = get_whatsapp_account(db, user_id=user_id, account_id=account_id)
    return gowa_automatic_target(account, production=production) if account is not None else None


def configured_gowa_activation(db: Session, user_id: UUID) -> GoWAAutomaticTarget | None:
    row = db.execute(select(User.auto_send_gowa_account_id, User.auto_send_recipient).where(
        User.id == user_id, User.auto_send_started_at.is_not(None)
    )).one_or_none()
    if row is None or row[0] is None:
        return None
    account_id, recipient = row
    return owned_gowa_target(db, user_id, account_id, production=recipient is None)


def lock_contact(db: Session, user_id: UUID, conversation_id: UUID) -> Contact | None:
    return db.scalar(
        select(Contact)
        .join(
            Conversation,
            (Conversation.user_id == Contact.user_id) & (Conversation.contact_id == Contact.id),
        )
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        .with_for_update(of=Contact, read=True)
    )


def record_withdrawal(db: Session, user_id: UUID, conversation_id: UUID) -> None:
    contact_id = (
        select(Conversation.contact_id)
        .where(Conversation.user_id == user_id, Conversation.id == conversation_id)
        .scalar_subquery()
    )
    db.execute(
        update(Contact)
        .where(
            Contact.user_id == user_id,
            Contact.id == contact_id,
            Contact.auto_send_withdrawn_at.is_(None),
        )
        .values(auto_send_withdrawn_at=func.clock_timestamp())
    )


def source_is_current(
    db: Session,
    user_id: UUID,
    conversation_id: UUID,
    source_id: UUID,
    started: datetime,
    reservation: UUID,
    *,
    batch_source: bool = False,
    production: bool = False,
) -> bool:
    source = db.scalar(
        select(Message).where(
            Message.id == source_id,
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.direction == "inbound",
            ~Message.is_historical,
            *((Message.whatsapp_message_id.startswith("gowa:"),) if production else ()),
            *(() if batch_source else (
                Message.created_at >= started,
                Message.message_timestamp >= (started if production else func.date_trunc("second", started)),
            )),
        )
    )
    now = datetime.now(UTC)
    if source is None or not now - CUSTOMER_SERVICE_WINDOW < source.message_timestamp <= now:
        return False
    scope = (Message.user_id == user_id, Message.conversation_id == conversation_id)
    newest = db.scalar(
        select(Message.id)
        .where(*scope, Message.direction == "inbound")
        .order_by(Message.message_timestamp.desc(), Message.id.desc())
        .limit(1)
    )
    if newest != source_id:
        return False
    return not db.scalar(
        select(
            exists().where(
                *scope,
                Message.direction == "outbound",
                or_(
                    Message.created_at >= source.created_at,
                    Message.message_timestamp >= source.message_timestamp,
                ),
                Message.idempotency_key.is_distinct_from(reservation),
                Message.automatic_send_id.is_distinct_from(reservation),
            )
        )
    )


def covers_unanswered_burst(
    db: Session, user_id: UUID, conversation_id: UUID, message_ids: tuple[UUID, ...]
) -> bool:
    return not db.scalar(
        select(
            exists().where(*_unanswered(user_id, conversation_id), Message.id.not_in(message_ids))
        )
    )


def reviewed_since_inbound(
    db: Session,
    user_id: UUID,
    conversation_id: UUID,
    anchor_id: UUID,
    *,
    pilot_started: datetime | None = None,
) -> bool:
    """A manually answered or unprocessable turn must not hide a possible opt-out."""
    anchor = aliased(Message)
    receipt = IntelligenceEntry
    transcript = (
        select(func.min(MessageTranscription.transcription_text))
        .where(
            MessageTranscription.user_id == Message.user_id,
            MessageTranscription.message_id == Message.id,
            MessageTranscription.status == "completed",
        )
        .having(func.count() == 1)
        .correlate(Message)
        .scalar_subquery()
    )
    source_text = case((Message.message_type == "audio", transcript), else_=Message.content)
    latest_review_safe = (
        select(
            and_(
                func.cardinality(receipt.issues) == 0,
                receipt.source_text == source_text,
            )
        )
        .where(
            receipt.user_id == Message.user_id,
            receipt.conversation_id == Message.conversation_id,
            receipt.message_id == Message.id,
            receipt.speaker == "customer",
        )
        .order_by(receipt.position.desc())
        .limit(1)
        .correlate(Message)
        .scalar_subquery()
    )
    review_scope = or_(
        tuple_(Message.message_timestamp, Message.id)
        >= tuple_(anchor.message_timestamp, anchor.id),
        Message.created_at >= anchor.created_at,
    )
    if pilot_started is not None:
        review_scope = or_(review_scope, Message.created_at >= pilot_started)
    unchecked = (
        select(Message.id)
        .join(anchor, anchor.id == anchor_id)
        .where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.direction == "inbound",
            review_scope,
            latest_review_safe.is_distinct_from(True),
        )
    )
    return not db.scalar(select(unchecked.exists()))


def generation_is_current(
    db: Session, user_id: UUID, conversation_id: UUID, generation: int
) -> bool:
    return bool(
        db.scalar(
            select(
                exists().where(
                    ReplyPreparation.user_id == user_id,
                    ReplyPreparation.conversation_id == conversation_id,
                    ReplyPreparation.generation == generation,
                    ReplyPreparation.status == "ready",
                )
            )
        )
    )


def _outgoing_join():
    return and_(
        Message.user_id == Activity.user_id,
        Message.conversation_id == Activity.conversation_id,
        or_(Message.idempotency_key == Activity.id, Message.automatic_send_id == Activity.id),
        Message.direction == "outbound",
    )


def gallery_delivery_blocked(db: Session, reservation: UUID, item_key: UUID) -> bool:
    return bool(
        db.scalar(
            select(
                exists().where(
                    Message.automatic_send_id == reservation,
                    Message.idempotency_key != item_key,
                    Message.status.not_in(("sent", "delivered", "read")),
                )
            )
        )
    )


def earlier_delivery_blocked(
    db: Session, user_id: UUID, started: datetime, *, except_id: UUID
) -> bool:
    unresolved = (
        select(Activity.id)
        .outerjoin(Message, _outgoing_join())
        .where(
            Activity.user_id == user_id,
            Activity.id != except_id,
            or_(
                Message.status.in_(("pending", "sent")),
                and_(
                    Activity.outcome.in_(("reserved", "submitted", "uncertain", "failed")),
                    Activity.created_at >= started,
                    or_(
                        Message.status.is_(None),
                        Message.status == "failed",
                    ),
                ),
            ),
        )
    )
    return bool(db.scalar(select(unresolved.exists())))


def reserve_activity(
    db: Session, user_id: UUID, conversation_id: UUID, source_id: UUID, reservation: UUID
) -> bool:
    return (
        db.scalar(
            insert(Activity)
            .values(
                id=reservation,
                user_id=user_id,
                conversation_id=conversation_id,
                source_message_id=source_id,
                outcome="reserved",
            )
            .on_conflict_do_nothing(constraint="uq_auto_send_source")
            .returning(Activity.id)
        )
        is not None
    )


def finish_activity(
    db: Session, user_id: UUID, reservation: UUID, outcome: str, started: datetime
) -> None:
    if outcome in ("failed", "uncertain"):
        db.execute(
            update(User)
            .where(User.id == user_id, User.auto_send_started_at == started)
            .values(auto_send_started_at=None, auto_send_recipient=None, auto_send_gowa_account_id=None)
        )
    db.execute(update(Activity).where(Activity.id == reservation).values(outcome=outcome))


def stop_for_failed_delivery(db: Session, message: Message) -> None:
    if message.idempotency_key is None:
        return
    automatic = exists().where(
        Activity.user_id == message.user_id,
        Activity.conversation_id == message.conversation_id,
        Activity.id == (message.automatic_send_id or message.idempotency_key),
        Activity.source_message_id.is_not(None),
    )
    stopped = db.scalar(
        update(User)
        .where(User.id == message.user_id, User.auto_send_started_at.is_not(None), automatic)
        .values(auto_send_started_at=None, auto_send_recipient=None, auto_send_gowa_account_id=None)
        .returning(User.id)
    )
    if stopped is not None:
        db.add(
            Activity(
                user_id=stopped,
                conversation_id=message.conversation_id,
                outcome="delivery_failed",
            )
        )


def set_enabled(
    db: Session, user_id: UUID, recipient: str | None, *, emergency: bool = False,
    gowa_account_id: UUID | None = None,
) -> bool:
    user = db.scalar(select(User).where(User.id == user_id, User.is_active).with_for_update())
    enabling = recipient is not None or gowa_account_id is not None
    if user is None or (enabling and not user.auto_prepare_replies):
        return False
    if (
        enabling
        and user.auto_send_started_at
        and user.auto_send_recipient == recipient
        and user.auto_send_gowa_account_id == gowa_account_id
    ):
        return True
    user.auto_send_started_at = db.scalar(select(func.clock_timestamp())) if enabling else None
    user.auto_send_recipient = recipient
    user.auto_send_gowa_account_id = gowa_account_id
    outcome = "emergency_stop" if emergency else ("enabled" if enabling else "disabled")
    if enabling and recipient is None:
        outcome = "production_enabled"
    db.add(Activity(user_id=user_id, outcome=outcome))
    return True


def status(db: Session, user_id: UUID, settings: AutomaticSettings | None) -> AutomaticSendingStatus:
    delivery_status = (
        select(Message.status)
        .where(_outgoing_join())
        .order_by(
            case(
                {"failed": 0, "pending": 1, "sent": 2, "delivered": 3, "read": 4},
                value=Message.status,
            )
        )
        .limit(1)
        .correlate(Activity)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Activity, delivery_status)
        .where(Activity.user_id == user_id)
        .order_by(Activity.created_at.desc(), Activity.id.desc())
        .limit(20)
    )
    return AutomaticSendingStatus(
        enabled=settings is not None and activation(db, user_id, settings) is not None,
        test_recipient_configured=settings is not None and settings.automatic_recipient is not None,
        activity=[
            AutomaticSendEntry(
                id=entry.id,
                conversation_id=entry.conversation_id,
                source_message_id=entry.source_message_id,
                created_at=entry.created_at,
                outcome=entry.outcome,
                delivery_status=delivery,
            )
            for entry, delivery in rows
        ],
    )
