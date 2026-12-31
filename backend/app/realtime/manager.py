import asyncio
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from uuid import UUID

from app.core.admission import protection_settings
from app.realtime.schemas import RealtimeEvent


class ConnectionLimitReached(Exception):
    pass


class Subscription:
    def __init__(self, capacity: int) -> None:
        self.loop = asyncio.get_running_loop()
        self._events: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue(capacity)
        self._closed = False

    async def next_event(self) -> RealtimeEvent | None:
        return await self._events.get()

    def enqueue(self, event: RealtimeEvent) -> None:
        if self._closed:
            return
        if self._events.full():
            # Disconnect instead of silently skipping notifications for slow clients.
            self.close()
        else:
            self._events.put_nowait(event)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        while not self._events.empty():
            self._events.get_nowait()
        self._events.put_nowait(None)


class ConnectionManager:
    def __init__(self, *, queue_capacity: int = 64) -> None:
        self._queue_capacity = queue_capacity
        self._subscriptions: dict[UUID, set[Subscription]] = defaultdict(set)
        self._lock = Lock()

    @contextmanager
    def subscribe(self, user_id: UUID) -> Iterator[Subscription]:
        subscription = Subscription(self._queue_capacity)
        with self._lock:
            limits = protection_settings()
            if (
                len(self._subscriptions.get(user_id, ())) >= limits.websocket_per_owner
                or sum(map(len, self._subscriptions.values())) >= limits.websocket_total
            ):
                raise ConnectionLimitReached
            self._subscriptions[user_id].add(subscription)
        try:
            yield subscription
        finally:
            subscription.close()
            with self._lock:
                subscriptions = self._subscriptions[user_id]
                subscriptions.remove(subscription)
                if not subscriptions:
                    del self._subscriptions[user_id]

    def publish(self, user_id: UUID, event: RealtimeEvent) -> None:
        # Database request handlers run in worker threads; enqueue on each socket's loop.
        with self._lock:
            subscriptions = tuple(self._subscriptions.get(user_id, ()))
        for subscription in subscriptions:
            try:
                subscription.loop.call_soon_threadsafe(subscription.enqueue, event)
            except RuntimeError:
                # A worker can finish committing while the server's loop is shutting down.
                continue

    def require_resync(self) -> None:
        # Closing each subscription makes clients run their existing reconnect refresh.
        with self._lock:
            subscriptions = tuple(
                subscription for group in self._subscriptions.values() for subscription in group
            )
        for subscription in subscriptions:
            try:
                subscription.loop.call_soon_threadsafe(subscription.close)
            except RuntimeError:
                continue


connection_manager = ConnectionManager()


def get_connection_manager() -> ConnectionManager:
    return connection_manager
