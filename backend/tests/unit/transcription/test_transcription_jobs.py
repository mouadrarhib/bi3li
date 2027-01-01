from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.core.config import ASRSettings
from app.transcription.errors import TranscriptionError
from app.transcription.jobs import process_next_transcription
from app.transcription.models import MessageTranscription
from app.transcription.provider import TranscriptionProvider
from app.transcription.schemas import TranscriptionResult
from app.whatsapp.media import MediaStorage

NOW = datetime(2026, 12, 28, 21, tzinfo=UTC)


@pytest.fixture
def job_run():
    db = MagicMock(spec=Session)
    storage = Mock(spec=MediaStorage)
    provider = Mock(spec=TranscriptionProvider)
    settings = ASRSettings(
        _env_file=None,
        connect_timeout_seconds=2,
        read_timeout_seconds=10,
        conversion_timeout_seconds=5,
    )
    job = MessageTranscription(
        id=uuid4(), user_id=uuid4(), attachment_id=uuid4(), status="pending", retry_count=0
    )
    with (
        patch("app.transcription.jobs.datetime") as clock,
        patch("app.transcription.jobs.lock_due_transcription", return_value=job) as claim,
        patch("app.transcription.jobs.lock_transcription_claim", return_value=job) as lock,
        patch("app.transcription.jobs.transcribe_attachment") as transcribe,
        patch("app.transcription.jobs.notify_terminal_transcription") as notify,
    ):
        clock.now.return_value = NOW
        yield db, storage, provider, settings, job, claim, lock, transcribe, notify


def test_transcription_claim_commits_before_inference_and_saves_result(job_run):
    db, storage, provider, settings, job, claim, lock, transcribe, notify = job_run
    result = TranscriptionResult(text="سلام", language="Darija", processing_duration_seconds=1.25)
    token = None

    def infer(*args, **kwargs):
        nonlocal token
        db.begin.return_value.__exit__.assert_called_once_with(None, None, None)
        assert job.status == "processing"
        assert job.available_at == NOW + timedelta(seconds=57)
        token = job.claim_token
        assert token is not None
        return result

    transcribe.side_effect = infer

    assert process_next_transcription(db, storage, provider, settings)

    claim.assert_called_once_with(db, now=NOW)
    lock.assert_called_once_with(
        db, transcription_id=job.id, user_id=job.user_id, claim_token=token
    )
    transcribe.assert_called_once_with(
        db,
        user_id=job.user_id,
        attachment_id=job.attachment_id,
        storage=storage,
        provider=provider,
        conversion_timeout=5,
        max_audio_seconds=settings.max_audio_seconds,
        concurrency=settings.concurrency,
    )
    assert job.status == "completed"
    assert (job.transcription_text, job.detected_language, job.processing_duration) == (
        "سلام",
        "Darija",
        1.25,
    )
    assert job.available_at is job.claim_token is None
    notify.assert_called_once_with(db, job.id)
    assert db.begin.return_value.__exit__.call_count == 2


@pytest.mark.parametrize(
    ("kind", "retries", "status", "delay"),
    [
        ("unavailable", 0, "pending", 15),
        ("timeout", 1, "pending", 30),
        ("timeout", 2, "failed", None),
        ("invalid_audio", 0, "failed", None),
    ],
)
def test_transcription_retries_only_temporary_failures(job_run, kind, retries, status, delay):
    db, storage, provider, settings, job, _, _, transcribe, notify = job_run
    job.retry_count = retries
    transcribe.side_effect = TranscriptionError(kind, "private upstream error")

    assert process_next_transcription(db, storage, provider, settings)

    assert job.status == status
    assert job.claim_token is None
    assert "private upstream error" not in job.error_message
    if delay is not None:
        assert job.available_at == NOW + timedelta(seconds=delay)
        assert job.retry_count == retries + 1
        notify.assert_not_called()
    else:
        assert job.available_at is None
        assert job.retry_count == retries
        notify.assert_called_once_with(db, job.id)


@pytest.mark.parametrize(("retries", "expected"), [(0, "pending"), (2, "failed")])
def test_expired_claim_is_recovered_without_running_inference(job_run, retries, expected):
    db, storage, provider, settings, job, _, lock, transcribe, notify = job_run
    job.status = "processing"
    job.claim_token = uuid4()
    job.available_at = NOW - timedelta(seconds=1)
    job.retry_count = retries

    assert process_next_transcription(db, storage, provider, settings)

    assert job.status == expected
    assert job.claim_token is None
    assert job.error_message == "Voice transcription was interrupted."
    transcribe.assert_not_called()
    lock.assert_not_called()
    if expected == "failed":
        notify.assert_called_once_with(db, job.id)
    else:
        assert job.retry_count == 1
        assert job.available_at == NOW + timedelta(seconds=15)
        notify.assert_not_called()


def test_storage_failure_leaves_transcription_pending_without_spending_a_retry(job_run):
    db, storage, provider, settings, job, _, _, transcribe, notify = job_run
    job.retry_count = 2
    transcribe.side_effect = TranscriptionError("storage_unavailable", "private path")

    assert process_next_transcription(db, storage, provider, settings)

    assert job.status == "pending"
    assert job.retry_count == 2
    assert job.claim_token is None
    assert job.available_at == NOW + timedelta(minutes=5)
    assert "private path" not in job.error_message
    notify.assert_not_called()


def test_a_stale_worker_cannot_write_or_publish_a_result(job_run):
    db, storage, provider, settings, job, _, lock, transcribe, notify = job_run
    lock.return_value = None
    transcribe.return_value = TranscriptionResult(
        text="late result", language="Darija", processing_duration_seconds=99
    )

    assert process_next_transcription(db, storage, provider, settings)

    assert job.transcription_text is None
    notify.assert_not_called()


def test_worker_does_nothing_without_due_work(job_run):
    db, storage, provider, settings, _, claim, lock, transcribe, notify = job_run
    claim.return_value = None

    assert not process_next_transcription(db, storage, provider, settings)

    lock.assert_not_called()
    transcribe.assert_not_called()
    notify.assert_not_called()
