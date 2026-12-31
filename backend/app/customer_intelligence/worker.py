import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DeepSeekSettings
from app.customer_intelligence.jobs import process_next_intelligence
from app.customer_intelligence.provider import deepseek_client
from app.db.session import get_session_factory
from app.operations.telemetry import Heartbeat

logger = getLogger(__name__)


async def _run(stop: asyncio.Event, settings: DeepSeekSettings) -> None:
    heartbeat = Heartbeat("dossier")
    with deepseek_client(settings) as provider:
        while not stop.is_set():
            try:
                worked = await asyncio.to_thread(
                    process_next_intelligence, get_session_factory(), provider
                )
            except (SQLAlchemyError, ValidationError):
                logger.warning("Customer intelligence queue unavailable.")
                worked = False
            else:
                heartbeat.beat()
            if not worked:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2)
                except TimeoutError:
                    continue


@asynccontextmanager
async def intelligence_lifespan() -> AsyncIterator[None]:
    try:
        settings = DeepSeekSettings()
    except ValidationError:
        logger.info("Customer intelligence worker disabled: invalid DeepSeek configuration.")
        yield
        return
    if not settings.enabled:
        yield
        return
    stop = asyncio.Event()
    task = asyncio.create_task(_run(stop, settings))
    try:
        yield
    finally:
        stop.set()
        await task
