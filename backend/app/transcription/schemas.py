from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.transcription.models import TranscriptionStatus


class TranscriptionResult(BaseModel):
    text: str
    language: str | None
    processing_duration_seconds: float = Field(ge=0)


class AttachmentTranscription(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: TranscriptionStatus
    transcription_text: str | None
    detected_language: str | None
    model_name: str
    processing_duration: float | None
    retry_count: int
    error_message: str | None
    created_at: datetime
    updated_at: datetime
