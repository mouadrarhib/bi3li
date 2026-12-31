from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import MediaSettings
from app.whatsapp.media import MediaStorage


def get_media_storage() -> MediaStorage:
    try:
        settings = MediaSettings()
        return MediaStorage(
            settings.directory, ffmpeg=settings.ffmpeg, ffprobe=settings.ffprobe, policy=settings
        )
    except (ValidationError, OSError, RuntimeError):
        raise HTTPException(
            503, "Media storage unavailable", headers={"Cache-Control": "no-store"}
        ) from None
