from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from app.ai_admin.queries import current_price, database_time
from app.ai_admin.service import BATCH_REQUEST_BYTES, Rates, batch_policy_current
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.conversations.queries import CUSTOMER_SERVICE_WINDOW
from app.core.config import DeepSeekSettings, WhatsAppSettings
from app.operations.dispatch import RecoveryDispatchBlocked, require_dispatch_clearance
from app.reply_suggestions import automatic_queries, batch_queries, queries
from app.reply_suggestions.batch_models import ReplyBatch, ReplyBatchItem
from app.reply_suggestions.models import AutomaticSendActivity, ReplyPreparation
from app.whatsapp.automatic_target import AutomaticSettings

PREVIEW_AGE = timedelta(minutes=10)


class BatchConflict(Exception):
    pass


def send_target(db: Session, owner: UUID, meta: WhatsAppSettings | None) -> AutomaticSettings | None:
    gowa = automatic_queries.configured_gowa_activation(db, owner)
    # Production authorization covers new inbound replies, never a backlog.
    return None if gowa is not None and gowa.production else gowa or meta


def eligible_burst(
    db: Session, owner: UUID, conversation_id: UUID, *, mode: str,
    target: AutomaticSettings | None, activation_at: datetime | None, now: datetime,
) -> tuple[tuple[UUID, ...], str | None]:
    scope = (Message.user_id == owner, Message.conversation_id == conversation_id)
    latest = db.scalar(select(Message).where(
        *scope, Message.direction == "inbound", ~Message.is_historical,
    ).order_by(Message.message_timestamp.desc(), Message.id.desc()).limit(1))
    if latest is None:
        has_history = db.scalar(select(exists().where(*scope, Message.direction == "inbound")))
        return (), "history" if has_history else "no_inbound"
    if batch_queries.unresolved(db, owner, conversation_id):
        return (), "unresolved_send"
    if not queries.owns_unanswered_message(db, owner, conversation_id, latest.id):
        return (), "already_answered"
    if db.scalar(select(exists().where(
        *scope, Message.direction == "outbound", Message.status != "failed",
        Message.created_at >= latest.created_at,
    ))):
        return (), "already_answered"
    burst = queries.customer_burst(db, owner, conversation_id, auto_transcribe=False)
    if burst.waiting or burst.missing_audio:
        return (), "transcript_unavailable"
    if burst.too_large:
        return (), "burst_too_large"
    if (burst.latest_id != latest.id or not burst.readable_ids
            or not automatic_queries.covers_unanswered_burst(db, owner, conversation_id, burst.readable_ids)):
        return (), "unsupported_burst"
    prep = db.get(ReplyPreparation, (owner, conversation_id), populate_existing=True)
    if prep is not None:
        if prep.status in ("queued", "processing", "waiting_transcription"):
            return (), "already_queued"
        if (mode == "draft" and prep.status == "ready" and prep.message_id == latest.id
                and prep.read_version == db.scalar(select(Conversation.read_version)
                                                   .where(Conversation.id == conversation_id))):
            return (), "already_prepared"
    if mode == "send":
        if target is None or activation_at is None:
            return (), "sending_inactive"
        if not automatic_queries.matches_automatic_target(db, owner, conversation_id, target):
            return (), "unauthorized_recipient"
        if db.scalar(select(Contact.auto_send_withdrawn_at)
                     .join(Conversation, Conversation.contact_id == Contact.id)
                     .where(Conversation.user_id == owner, Conversation.id == conversation_id)) is not None:
            return (), "consent_withdrawn"
        if not now - CUSTOMER_SERVICE_WINDOW < latest.message_timestamp <= now:
            return (), "window_closed"
        if db.scalar(select(exists().where(
            AutomaticSendActivity.user_id == owner, AutomaticSendActivity.source_message_id == latest.id,
        ))):
            return (), "already_attempted"
    return burst.readable_ids, None


def preview(
    db: Session, owner: UUID, mode: str, provider: DeepSeekSettings | None, meta: WhatsAppSettings | None,
    *, cursor: str | None = None,
) -> tuple[ReplyBatch, str | None]:
    now = database_time(db)
    conversations, next_cursor = batch_queries.preview_page(db, owner, mode, cursor)
    db.execute(delete(ReplyBatch).where(
        ReplyBatch.user_id == owner, ReplyBatch.status == "preview",
        ReplyBatch.created_at < now - PREVIEW_AGE,
    ))
    target = send_target(db, owner, meta) if mode == "send" else None
    activation = automatic_queries.activation(db, owner, target) if target is not None else None
    price = current_price(db, provider.model) if provider is not None and provider.enabled else None
    available = price is not None and batch_policy_current(db, owner, now)
    batch = ReplyBatch(
        user_id=owner, mode=mode, status="preview", created_at=now, activation_at=activation,
        price_id=price.id if price else None, estimated_cost=0,
        truncated=next_cursor is not None, reason=None if available else "ai_unavailable",
    )
    db.add(batch)
    db.flush()
    rates = Rates(price.cached_input, price.uncached_input, price.output) if price else None
    selected = 0
    for index, conversation in enumerate(conversations):
        sources, reason = eligible_burst(
            db, owner, conversation.id, mode=mode, target=target, activation_at=activation, now=now,
        )
        if reason is None:
            if selected >= batch_queries.MAX_BATCH:
                sources, reason = (), "batch_limit"
            else:
                selected += 1
                if rates is not None:
                    batch.estimated_cost += batch_queries.MAX_ATTEMPTS * (
                        len(sources) * rates.ceiling(BATCH_REQUEST_BYTES, 8192)
                        + rates.ceiling(BATCH_REQUEST_BYTES, 512)
                    )
        db.add(ReplyBatchItem(
            batch_id=batch.id, user_id=owner, conversation_id=conversation.id, position=index,
            read_version=conversation.read_version, sources=list(sources),
            status="excluded" if reason else "eligible", reason=reason,
        ))
    db.flush()
    return batch, next_cursor


def approve(
    db: Session, batch: ReplyBatch, mode: str,
    provider: DeepSeekSettings | None, meta: WhatsAppSettings | None,
) -> None:
    if mode != batch.mode:
        raise BatchConflict("Preview mode changed")
    if batch.status != "preview":
        return  # The preview ID is the approval idempotency key.
    now = database_time(db)
    if batch.created_at < now - PREVIEW_AGE:
        raise BatchConflict("Preview expired")
    price = current_price(db, provider.model) if provider is not None and provider.enabled else None
    if price is None or price.id != batch.price_id or not batch_policy_current(db, batch.user_id, now, lock=True):
        raise BatchConflict("AI unavailable or quote changed")
    if mode == "send":
        target = send_target(db, batch.user_id, meta)
        if (target is None or batch.activation_at is None
                or automatic_queries.activation(db, batch.user_id, target) != batch.activation_at):
            raise BatchConflict("Automatic sending unavailable or changed")
        try:
            require_dispatch_clearance(db)
        except RecoveryDispatchBlocked as exc:
            raise BatchConflict("Automatic sending unavailable or changed") from exc
    items = db.scalars(select(ReplyBatchItem).where(
        ReplyBatchItem.batch_id == batch.id, ReplyBatchItem.status == "eligible",
    )).all()
    if not items:
        raise BatchConflict("No eligible conversations")
    batch.approved_at, batch.status = now, "running"
    for item in items:
        item.status = "queued"
    db.flush()  # The partial unique index also covers concurrent approval of two previews.
