from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.conversations.pagination import InvalidCursor, cursor_scope, decode_cursor, encode_cursor
from app.notifications import queries
from app.notifications.schemas import NotificationFilters, NotificationItem, NotificationPage


def process_reminders(sessions: sessionmaker[Session], *, limit: int = 50) -> int:
    if not 1 <= limit <= 200:
        raise ValueError("Reminder batch size must be between 1 and 200.")
    with sessions.begin() as db:
        return queries.publish_due(db, limit)


def read_page(
    sessions: sessionmaker[Session], user_id: UUID, filters: NotificationFilters,
) -> NotificationPage:
    scope = cursor_scope("notifications/v1", user_id, filters.account_id, filters.unread_only)
    cursor = decode_cursor(filters.cursor, scope) if filters.cursor else None
    if cursor is not None and cursor.timestamp is None:
        raise InvalidCursor
    with sessions.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        unread = queries.unread_count(db, user_id, filters.account_id)
        rows = db.execute(queries.page_query(user_id, filters, cursor)).mappings().all()
    items = [NotificationItem.model_validate(row) for row in rows[:filters.limit]]
    next_cursor = None
    if len(rows) > filters.limit:
        next_cursor = encode_cursor(scope, items[-1].published_at, items[-1].id)
    return NotificationPage(items=items, unread=unread, next_cursor=next_cursor)
