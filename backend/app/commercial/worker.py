import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger

from sqlalchemy.exc import SQLAlchemyError

from app.commercial.refresh import refresh_batch
from app.db.session import get_session_factory
from app.notifications.service import process_reminders
from app.operations.telemetry import Heartbeat

logger = getLogger(__name__)


async def _run(stop: asyncio.Event) -> None:
    projector = Heartbeat("commercial")
    reminders = Heartbeat("notifications")
    while not stop.is_set():
        sessions = get_session_factory()
        try:
            worked = await asyncio.to_thread(refresh_batch, sessions)
        except (SQLAlchemyError, ValueError):
            logger.warning("Commercial projection refresh unavailable; will retry.")
            worked = 0
        else:
            projector.beat()
        try:
            worked += await asyncio.to_thread(process_reminders, sessions)
        except SQLAlchemyError:
            logger.warning("Commercial reminders unavailable; will retry.")
        else:
            reminders.beat()
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=3)
            except TimeoutError:
                pass


@asynccontextmanager
async def commercial_projection_lifespan() -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(_run(stop))
    try:
        yield
    finally:
        stop.set()
        await task
