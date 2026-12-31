from dataclasses import dataclass
from datetime import datetime, timedelta
from logging import getLogger
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import func
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import background_ai
from app.assistance.queries import inbox_version
from app.assistance.service import record_locked
from app.core.config import WhatsAppSettings
from app.customer_intelligence.persistence import AnalysisBusy, PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import (
    DeepSeekExtractor,
    ExtractionError,
    TransientExtractionError,
)
from app.reply_suggestions import automatic_queries, queries
from app.reply_suggestions.automatic import (
    AutomaticCandidate,
    prepared_activation,
    record_withdrawal,
    send_prepared,
)
from app.reply_suggestions.models import JobStatus, ReplyPreparation
from app.reply_suggestions.schemas import SuggestedReply
from app.reply_suggestions.service import suggest_reply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.media import MediaStorage

LEASE = timedelta(seconds=120)
MAX_ATTEMPTS = 3
TRANSCRIPTION_CHECK = timedelta(seconds=5)
logger = getLogger("uvicorn.error.bi3li.reply_preparation")


@dataclass(frozen=True)
class Claim:
    user_id: UUID
    conversation_id: UUID
    generation: int
    token: UUID
    read_version: int
    messages: tuple[UUID, ...]
    queued_at: datetime

    @property
    def message_id(self) -> UUID:
        return self.messages[-1]


def _transition(
    db: Session,
    job: ReplyPreparation,
    status: JobStatus,
    *,
    delay: timedelta | None = None,
    suggestion: SuggestedReply | None = None,
) -> None:
    job.status = status
    job.available_at = func.clock_timestamp() + delay if delay is not None else None
    job.suggestion = suggestion.model_dump(mode="json") if suggestion is not None else None
    queries.notify_preparation(db, job.user_id, job.conversation_id)


def _release(job: ReplyPreparation) -> None:
    job.claim_token = None
    job.lease_until = None


def _claim(db: Session, *, auto_transcribe: bool) -> tuple[bool, Claim | None]:
    job = queries.lock_due_preparation(db)
    if job is None:
        return False, None
    _release(job)
    version = queries.read_version(db, job.user_id, job.conversation_id)
    burst = queries.customer_burst(
        db,
        job.user_id,
        job.conversation_id,
        auto_transcribe=auto_transcribe,
    )
    job.message_id = burst.latest_id
    job.read_version = version
    if version is None or burst.latest_id is None:
        _transition(db, job, "idle")
    elif burst.waiting:
        if job.status != "waiting_transcription":
            _transition(db, job, "waiting_transcription", delay=TRANSCRIPTION_CHECK)
        else:
            job.available_at = func.clock_timestamp() + TRANSCRIPTION_CHECK
    elif burst.missing_audio or burst.too_large:
        logger.info(
            "reply_preparation conversation_id=%s source_message_id=%s outcome=human_review "
            "reason=%s",
            job.conversation_id, burst.latest_id,
            "missing_transcript" if burst.missing_audio else "burst_too_large",
        )
        _transition(
            db,
            job,
            "ready",
            suggestion=SuggestedReply(
                suggested_reply=None,
                supporting_resource_ids=[],
                human_assistance_required=True,
            ),
        )
    elif job.attempts >= MAX_ATTEMPTS:
        _transition(db, job, "failed")
    else:
        if not burst.readable_ids:
            _transition(db, job, "idle")
            return True, None
        token = uuid4()
        job.claim_token = token
        job.lease_until = func.clock_timestamp() + LEASE
        job.attempts += 1
        _transition(db, job, "processing", delay=LEASE)
        return True, Claim(
            job.user_id,
            job.conversation_id,
            job.generation,
            token,
            version,
            burst.readable_ids,
            job.queued_at,
        )
    return True, None


def _current_claim(db: Session, claim: Claim) -> ReplyPreparation | None:
    job = queries.lock_claim(db, claim.user_id, claim.conversation_id, claim.token)
    if job is None:
        return None
    if job.generation != claim.generation:
        _release(job)
        return None
    if queries.read_version(
        db, claim.user_id, claim.conversation_id
    ) != claim.read_version or not queries.owns_unanswered_message(
        db, claim.user_id, claim.conversation_id, claim.message_id
    ):
        _release(job)
        _transition(db, job, "idle")
        return None
    return job


def _renew(sessions: sessionmaker[Session], claim: Claim) -> bool:
    with sessions.begin() as db:
        job = _current_claim(db, claim)
        if job is None:
            return False
        job.lease_until = func.clock_timestamp() + LEASE
        job.available_at = job.lease_until
        return True


def process_next_preparation(
    sessions: sessionmaker[Session],
    provider: DeepSeekExtractor,
    storage: MediaStorage,
    guidance: dict[str, str],
    *,
    auto_transcribe: bool,
    transport: tuple[WhatsAppSettings, WhatsAppCloudClient] | None = None,
) -> bool:
    with sessions.begin() as db:
        worked, claim = _claim(db, auto_transcribe=auto_transcribe)
    if claim is None:
        return worked

    clock_started = perf_counter()
    owner = {"user_id": claim.user_id, "conversation_id": claim.conversation_id}
    intelligence = PersistentConversationAnalysis(sessions, **owner)
    with sessions.begin() as db:
        gowa = automatic_queries.configured_gowa_activation(db, claim.user_id)
    send_transport = (gowa, None) if gowa is not None else transport
    started = prepared_activation(sessions, send_transport[0], **owner) if send_transport else None
    failure = None
    retry = False
    try:
        # Receipts are reused across bursts, retries, and restarts. Reply generation runs once
        # for the newest message, using the existing prompt and earlier turns as context.
        for message_id in claim.messages:
            if not _renew(sessions, claim):
                return True
            with background_ai(claim.queued_at):
                analysis = analyze_message(intelligence, message_id, provider)
            if started is not None and analysis.validation.issues:
                logger.info(
                    "extraction_review source_message_id=%s reused_receipt=%s issue_codes=%s",
                    message_id, analysis.reused_receipt, ",".join(analysis.validation.issues),
                )
            if started is not None:
                with sessions.begin() as db:
                    refused = intelligence.message_permission(db) is False
                if refused:
                    record_withdrawal(sessions, **owner)
        if not _renew(sessions, claim):
            return True
        with background_ai(claim.queued_at):
            result = suggest_reply(
                sessions,
                provider,
                storage,
                guidance,
                **owner,
                message_id=claim.message_id,
                burst_message_ids=claim.messages[:-1],
                **({"automatic": True} if started is not None else {}),
            )
        if started is not None and result._withdrawn:
            record_withdrawal(sessions, **owner)
    except AnalysisBusy:
        with sessions.begin() as db:
            job = _current_claim(db, claim)
            if job is not None:
                job.attempts -= 1
                _release(job)
                _transition(db, job, "queued", delay=timedelta(seconds=2))
        return True
    except (LookupError, ValueError, MessageUnavailable, ExtractionError, OSError) as error:
        failure = type(error).__name__
        retry = isinstance(error, TransientExtractionError)
        result = None

    with sessions.begin() as db:
        # Intake locks the conversation before the preparation job. Take locks in that order.
        signals = result._assistance if result is not None else set()
        if signals and inbox_version(db, **owner, lock=True) != claim.read_version:
            signals = set()
        job = _current_claim(db, claim)
        if job is None:
            return True
        _release(job)
        if result is not None:
            if signals:
                record_locked(db, **owner, signals=signals)
            _transition(db, job, "ready", suggestion=result)
        elif retry and job.attempts < MAX_ATTEMPTS:
            _transition(db, job, "queued", delay=timedelta(seconds=10 * 2 ** (job.attempts - 1)))
        else:
            _transition(db, job, "failed")
        status, attempt = job.status, job.attempts
    logger.info(
        "reply_preparation conversation_id=%s source_message_id=%s automatic_candidate=%s "
        "outcome=%s attempt=%s error_type=%s duration_ms=%.0f",
        claim.conversation_id, claim.message_id, started is not None, status, attempt, failure,
        (perf_counter() - clock_started) * 1000,
    )
    if started is not None and send_transport is not None and result is not None:
        settings, client = send_transport
        send_prepared(
            sessions,
            client,
            settings,
            storage,
            AutomaticCandidate(
                **owner,
                messages=claim.messages,
                generation=claim.generation,
                read_version=claim.read_version,
                started=started,
                ai_queued_at=claim.queued_at if isinstance(provider, DeepSeekExtractor) and provider.accounting else None,
            ),
            result,
        )
    return True
