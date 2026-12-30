import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DeepSeekSettings, MediaSettings, ReplyGuidanceSettings
from app.customer_intelligence.provider import deepseek_client
from app.db.session import get_session_factory
from app.reply_suggestions.guidance import GuidanceUnavailable, load_guidance
from app.reply_suggestions.preparation import process_next_preparation
from app.whatsapp.media import MediaStorage

WORKER_COUNT = 2
logger = getLogger(__name__)


async def _run(
    stop: asyncio.Event,
    settings: DeepSeekSettings,
    storage: MediaStorage,
    guidance: dict[str, str],
    *,
    auto_transcribe: bool,
) -> None:
    with deepseek_client(settings) as provider:
        while not stop.is_set():
            try:
                worked = await asyncio.to_thread(
                    process_next_preparation,
                    get_session_factory(),
                    provider,
                    storage,
                    guidance,
                    auto_transcribe=auto_transcribe,
                )
            except (SQLAlchemyError, ValidationError):
                logger.warning("Automatic reply preparation queue unavailable")
                worked = False
            if not worked:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2)
                except TimeoutError:
                    continue


@asynccontextmanager
async def reply_preparation_lifespan(*, auto_transcribe: bool) -> AsyncIterator[bool]:
    try:
        settings = DeepSeekSettings()
    except ValidationError:
        yield False
        return
    if not settings.enabled:
        yield False
        return
    try:
        media = MediaSettings()
        storage = MediaStorage(media.directory, ffmpeg=media.ffmpeg, ffprobe=media.ffprobe)
        guidance = load_guidance(ReplyGuidanceSettings())
    except (ValidationError, GuidanceUnavailable, OSError, RuntimeError):
        logger.info(
            "Automatic reply workers unavailable; check AI, media and guidance configuration"
        )
        yield False
        return

    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(
            _run(stop, settings, storage, guidance, auto_transcribe=auto_transcribe)
        )
        for _ in range(WORKER_COUNT)
    ]
    try:
        yield True
    finally:
        stop.set()
        await asyncio.gather(*tasks)
