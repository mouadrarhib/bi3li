from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.queries import database_time
from app.ai_admin.service import approved_batch_ai, background_ai, batch_policy_current
from app.assistance.service import record_locked
from app.conversations.queries import lock_inbound_version
from app.conversations.service import AutomaticDispatchBlocked
from app.core.config import WhatsAppSettings
from app.customer_intelligence.persistence import AnalysisBusy, PersistentConversationAnalysis
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import AIUnavailable, DeepSeekExtractor, ExtractionError
from app.operations.storage import storage_is_critical
from app.reply_suggestions import automatic_queries, batch_queries, queries
from app.reply_suggestions.automatic import AutomaticCandidate, record_withdrawal, send_prepared
from app.reply_suggestions.batch_models import ReplyBatchItem
from app.reply_suggestions.batch_queries import BatchClaim
from app.reply_suggestions.batch_service import eligible_burst, send_target
from app.reply_suggestions.models import AutomaticSendActivity, ReplyPreparation
from app.reply_suggestions.schemas import SuggestedReply
from app.reply_suggestions.service import suggest_reply
from app.resource_recommendations.queries import MessageUnavailable
from app.whatsapp.automatic_target import AutomaticSettings, GoWAAutomaticTarget
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.media import MediaStorage


class BatchSkipped(Exception):
    pass


class BatchStoragePaused(Exception):
    pass


def _check(
    db: Session, claim: BatchClaim, meta: WhatsAppSettings | None, *, check_burst: bool = True,
) -> tuple[AutomaticSettings | None, datetime]:
    scope = {"user_id": claim.user_id, "conversation_id": claim.conversation_id}
    if lock_inbound_version(db, **scope) != claim.version:
        raise BatchSkipped("changed")
    now = database_time(db)
    item = _running_item(db, claim)
    if not batch_policy_current(db, claim.user_id, claim.approved_at, lock=not check_burst):
        raise AIUnavailable("AI unavailable.")
    target = send_target(db, claim.user_id, meta) if claim.mode == "send" else None
    if claim.mode == "send" and (
        target is None or automatic_queries.activation(db, claim.user_id, target) != claim.activation_at
    ):
        raise BatchSkipped("sending_inactive")
    if check_burst:
        sources, reason = eligible_burst(
            db, claim.user_id, claim.conversation_id, mode=claim.mode, target=target,
            activation_at=claim.activation_at, now=now,
        )
        if reason is not None or sources != claim.sources:
            raise BatchSkipped(reason or "changed")
    item.lease_until = now + batch_queries.LEASE
    return target, now


def _running_item(db: Session, claim: BatchClaim) -> ReplyBatchItem:
    owned = batch_queries.owned_claim(db, claim)
    if owned is None or owned[0].status != "running":
        raise BatchSkipped("stopped")
    _, item = owned
    if item.lease_until is None or item.lease_until <= database_time(db):
        raise BatchSkipped("lease_expired")
    return item


def _publish_draft(db: Session, claim: BatchClaim, result: SuggestedReply) -> None:
    scope = {"user_id": claim.user_id, "conversation_id": claim.conversation_id}
    job = db.get(ReplyPreparation, (claim.user_id, claim.conversation_id), with_for_update=True)
    if job is None:
        job = ReplyPreparation(**scope, generation=0)
        db.add(job)
    job.generation += 1
    job.batch_draft, job.status, job.attempts = True, "ready", 0
    job.claim_token = job.lease_until = job.available_at = None
    job.message_id, job.read_version = claim.sources[-1], claim.version
    job.suggestion = result.model_dump(mode="json")
    if result._assistance:
        record_locked(db, **scope, signals=result._assistance)
    queries.notify_preparation(db, **scope)


def _recover_send(db: Session, claim: BatchClaim) -> str | None:
    if claim.mode != "send":
        return None
    return db.scalar(select(AutomaticSendActivity.outcome).where(
        AutomaticSendActivity.id == claim.reservation,
        AutomaticSendActivity.user_id == claim.user_id,
        AutomaticSendActivity.source_message_id == claim.sources[-1],
    ))


def _finish(
    db: Session, claim: BatchClaim, status: str, reason: str | None,
    *, block: bool = False,
) -> None:
    owned = batch_queries.owned_claim(db, claim)
    if owned is None:
        return
    batch, item = owned
    item.status, item.reason = status, reason
    item.claim_token = item.lease_until = None
    if block and batch.status == "running":
        batch_queries.end_batch(db, batch, "blocked", reason or "stopped")
    db.flush()
    batch_queries.finish_if_empty(db, batch)


def _finish_send(db: Session, claim: BatchClaim, outcome: str) -> None:
    if outcome == "submitted":
        _finish(db, claim, "submitted", None)
    elif outcome == "human_review":
        _finish(db, claim, "review", outcome)
    elif outcome in ("reserved", "uncertain", "failed", "delivery_blocked"):
        reason = "uncertain" if outcome == "reserved" else outcome
        _finish(db, claim, "failed", reason, block=True)
    else:
        _finish(db, claim, "skipped", outcome)


def process_next_batch(
    sessions: sessionmaker[Session], provider: DeepSeekExtractor, storage: MediaStorage,
    guidance: dict[str, str], *, transport: tuple[WhatsAppSettings, WhatsAppCloudClient] | None = None,
) -> bool:
    if storage_is_critical(media_root=storage.root):
        return False
    with sessions.begin() as db:
        worked, claim = batch_queries.claim_next(db)
        if claim is None:
            return worked
        previous = _recover_send(db, claim)
        if previous is not None:
            _finish_send(db, claim, previous)
            return True
        item = batch_queries.owned_claim(db, claim)
        if item is not None and item[1].attempts > batch_queries.MAX_ATTEMPTS:
            _finish(db, claim, "failed", "interrupted")
            return True

    meta = transport[0] if transport else None
    scope = {"user_id": claim.user_id, "conversation_id": claim.conversation_id}
    intelligence = PersistentConversationAnalysis(sessions, **scope)
    admitted = False

    def check_admission(db: Session) -> None:
        nonlocal admitted
        if storage_is_critical(media_root=storage.root):
            raise BatchStoragePaused
        if lock_inbound_version(db, **scope) != claim.version:
            raise BatchSkipped("changed")
        _running_item(db, claim)
        admitted = True

    try:
        with approved_batch_ai(claim.approved_at, claim.price_id, check_admission):
            for message_id in claim.sources:
                with sessions.begin() as db:
                    _, queued = _check(db, claim, meta)
                with background_ai(queued):
                    result = analyze_message(intelligence, message_id, provider)
                if claim.mode == "send":
                    with sessions.begin() as db:
                        withdrawn = intelligence.message_permission(db) is False
                    if withdrawn:
                        record_withdrawal(sessions, **scope)
                        raise BatchSkipped("consent_withdrawn")
                if result.processing_outcome != "succeeded":
                    raise ExtractionError("Client fiche extraction needs review.")
            with sessions.begin() as db:
                _, queued = _check(db, claim, meta)
            with background_ai(queued):
                suggestion = suggest_reply(
                    sessions, provider, storage, guidance, **scope, message_id=claim.sources[-1],
                    burst_message_ids=claim.sources[:-1], automatic=claim.mode == "send",
                )

        with sessions.begin() as db:
            target, queued = _check(db, claim, meta)
            if claim.mode == "draft":
                _publish_draft(db, claim, suggestion)
                if suggestion.human_assistance_required:
                    _finish(db, claim, "review", "human_review")
                elif suggestion.suggested_reply is None and not suggestion.supporting_resource_ids:
                    _finish(db, claim, "skipped", "no_reply")
                else:
                    _finish(db, claim, "prepared", None)
                return True
            if suggestion._assistance:
                record_locked(db, **scope, signals=suggestion._assistance)

        assert target is not None and claim.activation_at is not None
        if suggestion._withdrawn:
            record_withdrawal(sessions, **scope)

        def guard(db: Session, reservation: UUID) -> None:
            if storage_is_critical(media_root=storage.root):
                raise AutomaticDispatchBlocked("storage_paused")
            try:
                _check(db, claim, meta, check_burst=False)
            except (BatchSkipped, AIUnavailable) as exc:
                raise AutomaticDispatchBlocked("stopped") from exc
            if batch_queries.unresolved(db, claim.user_id, claim.conversation_id, except_send=reservation):
                raise AutomaticDispatchBlocked("delivery_blocked")

        client = transport[1] if transport and not isinstance(target, GoWAAutomaticTarget) else None
        outcome = send_prepared(
            sessions, client, target, storage,
            AutomaticCandidate(**scope, messages=claim.sources, generation=0, read_version=claim.version,
                               started=claim.activation_at, ai_queued_at=queued),
            suggestion, approved_batch=guard, reservation_key=claim.reservation,
        )
        with sessions.begin() as db:
            _finish_send(db, claim, outcome or _recover_send(db, claim) or "stopped")
    except BatchStoragePaused:
        with sessions.begin() as db:
            owned = batch_queries.owned_claim(db, claim)
            if owned is not None:
                batch, item = owned
                if batch.status == "running":
                    item.status, item.reason = "queued", "storage_paused"
                    item.claim_token = item.lease_until = None
                    if not admitted:
                        item.attempts -= 1
                else:
                    _finish(db, claim, "skipped", "stopped")
    except BatchSkipped as exc:
        with sessions.begin() as db:
            _finish(db, claim, "skipped", str(exc), block=str(exc) == "sending_inactive")
    except AIUnavailable:
        with sessions.begin() as db:
            _finish(db, claim, "failed", "ai_unavailable", block=True)
    except AnalysisBusy:
        with sessions.begin() as db:
            owned = batch_queries.owned_claim(db, claim)
            if owned is not None:
                item = owned[1]
                item.attempts -= 1
                item.lease_until = database_time(db) + timedelta(seconds=3)
    except (ExtractionError, LookupError, MessageUnavailable, OSError, ValueError):
        with sessions.begin() as db:
            _finish(db, claim, "review", "processing_review")
    return True
