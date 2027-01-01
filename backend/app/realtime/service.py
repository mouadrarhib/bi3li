from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy.orm import Session

from app.notifications.push_queries import queue_incoming
from app.realtime.manager import connection_manager
from app.realtime.schemas import MessageEvent, RealtimeEvent

type PublishEvent = Callable[[UUID, RealtimeEvent], None]
type EventBatch = list[tuple[UUID, RealtimeEvent]]


@contextmanager
def event_transaction(
    db: Session, publish: PublishEvent | None = None, *, notify_push: bool = True,
) -> Iterator[EventBatch]:
    events: EventBatch = []
    with db.begin():
        yield events
        if notify_push:
            queue_incoming(db, [
                (user_id, event.data.conversation_id, event.data.message_id)
                for user_id, event in events
                if isinstance(event, MessageEvent) and event.type == "message.received"
            ])
    publish = publish if publish is not None else connection_manager.publish
    for user_id, event in events:
        publish(user_id, event)
