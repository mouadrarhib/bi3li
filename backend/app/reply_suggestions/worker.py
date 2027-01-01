import asyncio
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from logging import getLogger

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DeepSeekSettings, MediaSettings, ReplyGuidanceSettings, WhatsAppSettings
from app.customer_intelligence.provider import deepseek_client
from app.db.session import get_session_factory
from app.operations.telemetry import Heartbeat
from app.reply_suggestions.batch_worker import process_next_batch
from app.reply_suggestions.guidance import GuidanceUnavailable, load_guidance
from app.reply_suggestions.preparation import process_next_preparation
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.media import MediaStorage

WORKER_COUNT = 2
logger = getLogger("uvicorn.error.bi3li.reply_worker")


async def _run(
    stop: asyncio.Event,
    settings: DeepSeekSettings,
    storage: MediaStorage,
    guidance: dict[str, str],
    *,
    auto_transcribe: bool,
    sending: WhatsAppSettings | None,
    slot: int,
) -> None:
    heartbeat = Heartbeat(f"reply-{slot}")
    with ExitStack() as stack:
        provider = stack.enter_context(deepseek_client(settings))
        transport = None
        if sending is not None:
            transport = sending, stack.enter_context(WhatsAppCloudClient(sending))
        while not stop.is_set():
            try:
                worked = await asyncio.to_thread(
                    process_next_preparation,
                    get_session_factory(),
                    provider,
                    storage,
                    guidance,
                    auto_transcribe=auto_transcribe,
                    transport=transport,
                )
                if not worked:
                    worked = await asyncio.to_thread(
                        process_next_batch, get_session_factory(), provider, storage, guidance,
                        transport=transport,
                    )
            except (SQLAlchemyError, ValidationError):
                logger.warning("Automatic reply preparation queue unavailable")
                worked = False
            else:
                heartbeat.beat()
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
        logger.info("reply_workers status=disabled reason=invalid_deepseek_configuration")
        yield False
        return
    if not settings.enabled:
        logger.info("reply_workers status=disabled reason=deepseek_disabled")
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
    try:
        sending = WhatsAppSettings()
        if sending.automatic_recipient is None:
            sending = None
    except ValidationError:
        sending = None
    logger.info(
        "reply_workers status=ready count=%s test_target_configured=%s auto_transcribe=%s",
        WORKER_COUNT, sending is not None, auto_transcribe,
    )
    tasks = [
        asyncio.create_task(
            _run(
                stop, settings, storage, guidance, auto_transcribe=auto_transcribe, sending=sending,
                slot=slot,
            )
        )
        for slot in range(WORKER_COUNT)
    ]
    try:
        yield True
    finally:
        stop.set()
        await asyncio.gather(*tasks)
