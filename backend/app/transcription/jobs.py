from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.core.config import ASRSettings
from app.transcription.errors import ErrorKind, TranscriptionError
from app.transcription.models import MessageTranscription
from app.transcription.provider import TranscriptionProvider
from app.transcription.queries import (
    lock_due_transcription,
    lock_transcription_claim,
    notify_terminal_transcription,
    schedule_completed_transcript,
)
from app.transcription.schemas import TranscriptionResult
from app.transcription.service import transcribe_attachment
from app.whatsapp.media import MediaStorage

MAX_RETRIES = 2
RETRY_DELAY_SECONDS = 15
RETRYABLE_ERRORS = {"pending", "timeout", "unavailable", "bad_response"}
PUBLIC_ERRORS: dict[ErrorKind, str] = {
    "not_found": "Voice attachment unavailable.",
    "pending": "Voice attachment is not ready.",
    "busy": "Transcription capacity reached.",
    "unsupported_audio": "Unsupported voice attachment format.",
    "invalid_audio": "Voice attachment is invalid or too long.",
    "timeout": "Voice transcription timed out.",
    "unavailable": "Voice transcription service unavailable.",
    "storage_unavailable": "Voice storage is temporarily unavailable.",
    "bad_response": "Voice transcription service returned an invalid response.",
}


@dataclass(frozen=True)
class TranscriptionClaim:
    transcription_id: UUID
    user_id: UUID
    attachment_id: UUID
    token: UUID


def process_next_transcription(
    db: Session, storage: MediaStorage, provider: TranscriptionProvider, settings: ASRSettings
) -> bool:
    with db.begin():
        now = datetime.now(UTC)
        job = lock_due_transcription(db, now=now)
        if job is None:
            return False
        if job.status == "processing":
            _fail_attempt(db, job, now, "Voice transcription was interrupted.", retryable=True)
            return True

        token = uuid4()
        claim = TranscriptionClaim(job.id, job.user_id, job.attachment_id, token)
        job.status = "processing"
        job.claim_token = token
        job.error_message = None
        # Cover conversion, upload and inference timeouts, plus shutdown/commit headroom.
        job.available_at = now + timedelta(
            seconds=settings.conversion_timeout_seconds + settings.request_timeout_seconds + 30
        )

    try:
        result = transcribe_attachment(
            db,
            user_id=claim.user_id,
            attachment_id=claim.attachment_id,
            storage=storage,
            provider=provider,
            conversion_timeout=settings.conversion_timeout_seconds,
            max_audio_seconds=settings.max_audio_seconds,
            concurrency=settings.concurrency,
        )
    except TranscriptionError as exc:
        _finish_claim(db, claim, exc.kind)
    else:
        _finish_claim(db, claim, result)
    return True


def _finish_claim(
    db: Session, claim: TranscriptionClaim, outcome: ErrorKind | TranscriptionResult
) -> None:
    with db.begin():
        job = lock_transcription_claim(
            db,
            transcription_id=claim.transcription_id,
            user_id=claim.user_id,
            claim_token=claim.token,
        )
        if job is None:
            return  # The lease expired and a worker recovered this attempt.
        if isinstance(outcome, TranscriptionResult):
            job.status = "completed"
            job.transcription_text = outcome.text
            job.detected_language = outcome.language
            job.processing_duration = outcome.processing_duration_seconds
            job.available_at = None
            job.claim_token = None
            schedule_completed_transcript(db, job)
            notify_terminal_transcription(db, job.id)
        elif outcome in ("busy", "storage_unavailable"):
            job.status = "pending"
            job.claim_token = None
            if outcome == "storage_unavailable":
                job.error_message = PUBLIC_ERRORS[outcome]
            job.available_at = datetime.now(UTC) + timedelta(seconds=2 if outcome == "busy" else 300)
        else:
            _fail_attempt(
                db,
                job,
                datetime.now(UTC),
                PUBLIC_ERRORS[outcome],
                retryable=outcome in RETRYABLE_ERRORS,
            )


def _fail_attempt(
    db: Session, job: MessageTranscription, now: datetime, message: str, *, retryable: bool
) -> None:
    job.error_message = message
    job.claim_token = None
    if retryable and job.retry_count < MAX_RETRIES:
        job.available_at = now + timedelta(seconds=RETRY_DELAY_SECONDS * 2**job.retry_count)
        job.retry_count += 1
        job.status = "pending"
    else:
        job.status = "failed"
        job.available_at = None
        notify_terminal_transcription(db, job.id)
