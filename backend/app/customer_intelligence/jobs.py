from dataclasses import dataclass
from datetime import datetime, timedelta
from logging import getLogger
from uuid import UUID, uuid4

from sqlalchemy import func
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import background_ai
from app.customer_intelligence.job_queries import (
    has_job_receipt,
    lock_due_intelligence,
    lock_intelligence_claim,
)
from app.customer_intelligence.persistence import AnalysisBusy, PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import (
    ContextualExtractor,
    ExtractionError,
    TransientExtractionError,
)

logger = getLogger(__name__)
LEASE = timedelta(seconds=120)
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Claim:
    user_id: UUID
    conversation_id: UUID
    message_id: UUID
    token: UUID
    queued_at: datetime


def process_next_intelligence(
    sessions: sessionmaker[Session], provider: ContextualExtractor
) -> bool:
    with sessions.begin() as db:
        job = lock_due_intelligence(db)
        if job is None:
            return False
        if job.attempts >= MAX_ATTEMPTS:
            job.available_at = job.claim_token = None
            job.last_error = None if has_job_receipt(db, job) else "interrupted"
            return True
        token = uuid4()
        claim = Claim(job.user_id, job.conversation_id, job.message_id, token, job.queued_at)
        job.claim_token = token
        job.attempts += 1
        job.available_at = func.clock_timestamp() + LEASE

    store = PersistentConversationAnalysis(
        sessions, user_id=claim.user_id, conversation_id=claim.conversation_id
    )
    busy = False
    failure = None
    retry = False
    try:
        with background_ai(claim.queued_at):
            analyze_message(store, claim.message_id, provider)
    except AnalysisBusy:
        busy = True
    except (ExtractionError, LookupError, ValueError, OSError) as exc:
        failure = type(exc).__name__
        retry = isinstance(exc, TransientExtractionError)

    with sessions.begin() as db:
        job = lock_intelligence_claim(db, claim.message_id, claim.token)
        if job is None:
            return True  # A newer transcript or a new lease owns the job.
        job.claim_token = None
        job.available_at = None
        if busy:
            job.attempts -= 1
            job.available_at = func.clock_timestamp() + timedelta(seconds=2)
        else:
            job.last_error = failure
            if retry and job.attempts < MAX_ATTEMPTS:
                job.available_at = func.clock_timestamp() + timedelta(
                    seconds=10 * 2 ** (job.attempts - 1)
                )
            elif failure:
                logger.warning(
                    "intelligence_job message_id=%s outcome=failed error_type=%s",
                    claim.message_id, failure,
                )
    return True
