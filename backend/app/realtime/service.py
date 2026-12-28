from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy.orm import Session

from app.realtime.manager import connection_manager
from app.realtime.schemas import RealtimeEvent

type PublishEvent = Callable[[UUID, RealtimeEvent], None]
type EventBatch = list[tuple[UUID, RealtimeEvent]]


@contextmanager
def event_transaction(db: Session, publish: PublishEvent | None = None) -> Iterator[EventBatch]:
    events: EventBatch = []
    with db.begin():
        yield events
    publish = publish if publish is not None else connection_manager.publish
    for user_id, event in events:
        publish(user_id, event)
