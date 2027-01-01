from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.core.config import ASRSettings
from app.db.session import get_db
from app.transcription.errors import ErrorKind, TranscriptionError
from app.transcription.provider import FihriaProvider, TranscriptionProvider
from app.transcription.queries import save_manual_transcript
from app.transcription.schemas import TranscriptionResult
from app.transcription.service import transcribe_attachment
from app.whatsapp.media import MediaStorage
from app.whatsapp.media_dependencies import get_media_storage

router = APIRouter(prefix="/api/v1/transcription", tags=["transcription"])
NO_STORE = {"Cache-Control": "no-store"}
ERROR_STATUS: dict[ErrorKind, int] = {
    "not_found": 404,
    "pending": 409,
    "busy": 429,
    "unsupported_audio": 415,
    "invalid_audio": 422,
    "bad_response": 502,
    "unavailable": 503,
    "storage_unavailable": 503,
    "timeout": 504,
}


def get_asr_settings() -> ASRSettings:
    try:
        return ASRSettings()
    except ValidationError:
        raise HTTPException(503, "Transcription unavailable", headers=NO_STORE) from None


def get_transcription_provider(
    settings: Annotated[ASRSettings, Depends(get_asr_settings)],
) -> TranscriptionProvider:
    return FihriaProvider(settings)


@router.post("/attachments/{attachment_id}", dependencies=[Depends(limit_expensive)])
def transcribe_audio_attachment(
    attachment_id: UUID,
    response: Response,
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
    settings: Annotated[ASRSettings, Depends(get_asr_settings)],
    provider: Annotated[TranscriptionProvider, Depends(get_transcription_provider)],
) -> TranscriptionResult:
    try:
        result = transcribe_attachment(
            db,
            user_id=user.id,
            attachment_id=attachment_id,
            storage=storage,
            provider=provider,
            conversion_timeout=settings.conversion_timeout_seconds,
            max_audio_seconds=settings.max_audio_seconds,
            concurrency=settings.concurrency,
        )
    except TranscriptionError as exc:
        headers = {**NO_STORE, "Retry-After": "2"} if exc.kind == "busy" else NO_STORE
        raise HTTPException(ERROR_STATUS[exc.kind], str(exc), headers=headers) from None
    with db.begin():
        save_manual_transcript(db, user_id=user.id, attachment_id=attachment_id, result=result)
    response.headers.update(NO_STORE)
    return result
