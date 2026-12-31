from uuid import UUID

from sqlalchemy import Select, and_, case, func, literal, select, text, tuple_, update
from sqlalchemy.orm import Session

from app.commercial.models import CommercialProjection
from app.contacts.models import Contact
from app.conversations.models import Conversation
from app.conversations.pagination import CursorPosition
from app.notifications.models import CommercialNotification as Notification
from app.notifications.schemas import NotificationFilters
from app.whatsapp.models import WhatsAppAccount

NOTIFICATIONS_CHANNEL = "bi3li_commercial_notifications"
REMINDER_FORMAT = 3

_PUBLISH_DUE = text("""
    WITH due AS MATERIALIZED (
        SELECT n.id,
               CASE WHEN n.call_status IS NOT NULL THEN
                   CASE CAST(p.payload->>'callback_allowed' AS boolean)
                       WHEN true THEN 'allowed' WHEN false THEN 'refused' ELSE 'unknown' END
               END AS call_status
        FROM commercial_notifications n
        JOIN commercial_projections p
          ON (p.user_id, p.conversation_id) = (n.user_id, n.conversation_id)
        WHERE n.active AND n.published_at IS NULL
          AND n.scheduled_for <= transaction_timestamp()
          AND (n.kind <> 'overdue_action' OR n.scheduled_for < transaction_timestamp())
          AND p.format >= :format AND p.built_generation = p.generation
          AND EXISTS (
              SELECT 1 FROM jsonb_array_elements(p.payload->'actions') AS a
              WHERE a->>'record_id' = n.record_id
                AND CAST(a->'reminder'->>'occurrence' AS bigint) = n.occurrence
                AND CAST(a->'reminder'->>'scheduled_for' AS timestamptz) = n.scheduled_for
          )
        ORDER BY n.scheduled_for, n.id
        LIMIT :limit
        FOR SHARE OF p SKIP LOCKED
        FOR UPDATE OF n SKIP LOCKED
    )
    UPDATE commercial_notifications n
    SET published_at = transaction_timestamp(), call_status = due.call_status
    FROM due WHERE n.id = due.id
    RETURNING n.id
""")


def publish_due(db: Session, limit: int) -> int:
    # Holding the projection row stops a source invalidation from committing until publication.
    return len(db.execute(_PUBLISH_DUE, {"limit": limit, "format": REMINDER_FORMAT}).all())


def _account_scope(account_id: UUID):
    return select(Conversation.id).where(
        Conversation.user_id == Notification.user_id,
        Conversation.id == Notification.conversation_id,
        Conversation.whatsapp_account_id == account_id,
    ).exists()


def unread_count(db: Session, user_id: UUID, account_id: UUID | None = None) -> int:
    statement = select(func.count()).select_from(Notification).where(
        Notification.user_id == user_id, Notification.published_at.is_not(None),
        Notification.read_at.is_(None),
    )
    if account_id is not None:
        statement = statement.where(_account_scope(account_id))
    return db.execute(statement).scalar_one()


def page_query(
    user_id: UUID, filters: NotificationFilters, cursor: CursorPosition | None,
) -> Select:
    checking = and_(
        Notification.kind != "assistance",
        Notification.active,
        ~and_(
            CommercialProjection.format >= REMINDER_FORMAT,
            CommercialProjection.built_generation == CommercialProjection.generation,
        ).is_(True),
    )
    current = and_(Notification.active, ~checking)
    statement = select(
        Notification.id, Notification.conversation_id, Notification.record_id,
        Notification.kind, Notification.title, Notification.published_at, Notification.read_at,
        func.coalesce(func.nullif(Contact.profile_name, ""), Contact.phone_number).label("customer"),
        func.coalesce(func.nullif(WhatsAppAccount.display_name, ""), WhatsAppAccount.phone_number)
        .label("account"),
        case((Notification.kind == "assistance", "assistance"), else_="fiche_sales_record")
        .label("control"),
        case(
            (Notification.kind.not_in(("assistance", "document_verification")), Notification.scheduled_for),
        ).label("due_at"),
        case((checking, "checking"), (current, "active"), else_="inactive").label("state"),
        case((current, Notification.call_status)).label("call_status"),
    ).join(Conversation, and_(
        Conversation.user_id == Notification.user_id, Conversation.id == Notification.conversation_id,
    )).join(Contact, and_(
        Contact.user_id == Conversation.user_id, Contact.id == Conversation.contact_id,
    )).join(WhatsAppAccount, and_(
        WhatsAppAccount.user_id == Conversation.user_id,
        WhatsAppAccount.id == Conversation.whatsapp_account_id,
    )).outerjoin(CommercialProjection, and_(
        CommercialProjection.user_id == Conversation.user_id,
        CommercialProjection.conversation_id == Conversation.id,
    )).where(Notification.user_id == user_id, Notification.published_at.is_not(None))
    if filters.account_id is not None:
        statement = statement.where(Conversation.whatsapp_account_id == filters.account_id)
    if filters.unread_only:
        statement = statement.where(Notification.read_at.is_(None))
    if cursor is not None:
        statement = statement.where(
            tuple_(Notification.published_at, Notification.id) < (cursor.timestamp, cursor.id),
        )
    return statement.order_by(Notification.published_at.desc(), Notification.id.desc()).limit(
        filters.limit + 1,
    )


def mark_read(db: Session, user_id: UUID, notification_id: UUID, read: bool) -> bool:
    visible = (
        Notification.id == notification_id, Notification.user_id == user_id,
        Notification.published_at.is_not(None),
    )
    changed = db.scalar(update(Notification).where(
        *visible, Notification.read_at.is_(None) if read else Notification.read_at.is_not(None),
    ).values(read_at=func.clock_timestamp() if read else None).returning(Notification.id))
    return changed is not None or bool(db.scalar(select(
        select(literal(1)).where(*visible).exists(),
    )))


def mark_all_read(db: Session, user_id: UUID, account_id: UUID | None) -> None:
    statement = update(Notification).where(
        Notification.user_id == user_id, Notification.published_at.is_not(None),
        Notification.read_at.is_(None),
    )
    if account_id is not None:
        statement = statement.where(_account_scope(account_id))
    db.execute(statement.values(read_at=func.clock_timestamp()))
