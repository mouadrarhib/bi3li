import signal
import sys
from logging import basicConfig, getLogger
from time import sleep
from types import FrameType

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import ASRAutomationSettings, ASRSettings, MediaSettings
from app.db.session import get_session_factory
from app.operations.telemetry import Heartbeat
from app.transcription.jobs import process_next_transcription
from app.transcription.provider import FihriaProvider
from app.whatsapp.media import MediaStorage

logger = getLogger(__name__)
POLL_SECONDS = 2


def main() -> int:
    basicConfig(level="INFO")
    try:
        if not ASRAutomationSettings().auto_transcribe:
            logger.info("Automatic transcription is disabled. Set ASR_AUTO_TRANSCRIBE=true.")
            return 0
        settings = ASRSettings()
        media = MediaSettings()
        storage = MediaStorage(media.directory, ffmpeg=media.ffmpeg)
        factory = get_session_factory()
    except (ValidationError, OSError, RuntimeError):
        logger.error("Could not load transcription worker settings.")
        return 1

    stopping = False

    def stop_worker(_signum: int, _frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop_worker)
    signal.signal(signal.SIGTERM, stop_worker)
    provider = FihriaProvider(settings)
    heartbeat = Heartbeat("transcription")
    logger.info("Automatic voice transcription worker started.")
    while not stopping:
        try:
            with factory() as db:
                worked = process_next_transcription(db, storage, provider, settings)
        except SQLAlchemyError:
            logger.warning("Transcription queue unavailable. Check PostgreSQL and migrations.")
            worked = False
        else:
            heartbeat.beat()
        if not worked and not stopping:
            sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
