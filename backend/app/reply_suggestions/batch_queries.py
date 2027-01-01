from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import exists, func, or_, select, tuple_, update
from sqlalchemy.orm import Session

from app.ai_admin.queries import database_time
from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.conversations.pagination import cursor_scope, decode_cursor, encode_cursor
from app.operations.queries import unknown_sends
from app.reply_suggestions.batch_models import ReplyBatch, ReplyBatchItem
from app.reply_suggestions.batch_schemas import BatchConversation, BatchView
from app.whatsapp.models import WhatsAppAccount

LEASE = timedelta(minutes=2)
CONCURRENCY = 2
MAX_ATTEMPTS = 2
MAX_BATCH = 150
MAX_SCAN = 300


@dataclass(frozen=True)
class BatchClaim:
    batch_id: UUID
    user_id: UUID
    conversation_id: UUID
    token: UUID
    version: int
    sources: tuple[UUID, ...]
    mode: str
    approved_at: datetime
    activation_at: datetime | None
    price_id: int

    @property
    def reservation(self) -> UUID:
        return uuid5(self.batch_id, str(self.conversation_id))


def owner_batch(db: Session, user_id: UUID, batch_id: UUID, *, lock: bool = False) -> ReplyBatch | None:
    statement = select(ReplyBatch).where(ReplyBatch.user_id == user_id, ReplyBatch.id == batch_id)
    return db.scalar(statement.with_for_update() if lock else statement)


def latest_batch(db: Session, user_id: UUID) -> ReplyBatch | None:
    return db.scalar(select(ReplyBatch).where(
        ReplyBatch.user_id == user_id, ReplyBatch.approved_at.is_not(None)
    ).order_by((ReplyBatch.status == "running").desc(), ReplyBatch.approved_at.desc()).limit(1))


def preview_page(
    db: Session, owner: UUID, mode: str, cursor: str | None,
) -> tuple[list[Conversation], str | None]:
    scope = cursor_scope("reply-batch-preview", owner, mode)
    position = decode_cursor(cursor, scope) if cursor is not None else None
    statement = select(Conversation).where(Conversation.user_id == owner)
    if position is not None:
        if position.timestamp is None:
            statement = statement.where(Conversation.last_message_at.is_(None), Conversation.id < position.id)
        else:
            statement = statement.where(or_(
                tuple_(Conversation.last_message_at, Conversation.id) < (position.timestamp, position.id),
                Conversation.last_message_at.is_(None),
            ))
    rows = list(db.scalars(statement.order_by(
        Conversation.last_message_at.desc().nulls_last(), Conversation.id.desc()
    ).limit(MAX_SCAN + 1)))
    page = rows[:MAX_SCAN]
    if len(rows) <= MAX_SCAN:
        return page, None
    last = page[-1]
    return page, encode_cursor(scope, last.last_message_at, last.id)


def view(db: Session, batch: ReplyBatch, *, next_cursor: str | None = None) -> BatchView:
    rows = db.execute(
        select(ReplyBatchItem, Contact.profile_name, Contact.phone_number, WhatsAppAccount.provider)
        .join(Conversation, Conversation.id == ReplyBatchItem.conversation_id)
        .join(Contact, Contact.id == Conversation.contact_id)
        .join(WhatsAppAccount, WhatsAppAccount.id == Conversation.whatsapp_account_id)
        .where(ReplyBatchItem.batch_id == batch.id, ReplyBatchItem.user_id == batch.user_id)
        .order_by(ReplyBatchItem.position)
    )
    return BatchView(
        id=batch.id, mode=batch.mode, status=batch.status, estimated_cost=batch.estimated_cost,
        truncated=batch.truncated, reason=batch.reason, next_cursor=next_cursor,
        conversations=[
            BatchConversation(
                conversation_id=item.conversation_id, name=name or phone, provider=provider,
                status=item.status, reason=item.reason,
            )
            for item, name, phone, provider in rows
        ],
    )


def unresolved(db: Session, user_id: UUID, conversation_id: UUID, *, except_send: UUID | None = None) -> bool:
    statement = unknown_sends(all_pending=True).where(
        Message.user_id == user_id, Message.conversation_id == conversation_id,
    )
    if except_send is not None:
        statement = statement.where(
            Message.idempotency_key.is_distinct_from(except_send),
            Message.automatic_send_id.is_distinct_from(except_send),
        )
    return bool(db.scalar(select(statement.exists())))


def end_batch(db: Session, batch: ReplyBatch, status: str, reason: str) -> None:
    batch.status, batch.reason = status, reason
    db.execute(update(ReplyBatchItem).where(
        ReplyBatchItem.batch_id == batch.id, ReplyBatchItem.status == "queued",
    ).values(status="skipped", reason=reason))


def stop_running_batch(db: Session, owner: UUID) -> None:
    batch = db.scalar(select(ReplyBatch).where(
        ReplyBatch.user_id == owner, ReplyBatch.status == "running",
    ).with_for_update())
    if batch is not None:
        end_batch(db, batch, "cancelled", "stopped")


def finish_if_empty(db: Session, batch: ReplyBatch) -> None:
    if batch.status == "running" and not db.scalar(select(exists().where(
        ReplyBatchItem.batch_id == batch.id, ReplyBatchItem.status.in_(("queued", "processing")),
    ))):
        batch.status = "completed"


def claim_next(db: Session) -> tuple[bool, BatchClaim | None]:
    # Serialize admission across processes; never hold this lock during AI or transport.
    if not db.scalar(select(func.pg_try_advisory_xact_lock(20270102, 1))):
        return False, None
    now = database_time(db)
    active = (
        select(ReplyBatchItem.batch_id, ReplyBatchItem.conversation_id)
        .where(ReplyBatchItem.status == "processing", ReplyBatchItem.lease_until > now)
        .subquery()
    )
    if (db.scalar(select(func.count()).select_from(active)) or 0) >= CONCURRENCY:
        return False, None
    row = db.execute(
        select(ReplyBatch, ReplyBatchItem)
        .join(ReplyBatchItem, ReplyBatchItem.batch_id == ReplyBatch.id)
        .join(User, User.id == ReplyBatch.user_id)
        .where(or_(
            (ReplyBatchItem.status == "processing") & (ReplyBatchItem.lease_until <= now),
            (ReplyBatchItem.status == "queued") & (ReplyBatch.status == "running")
            & ReplyBatchItem.conversation_id.not_in(select(active.c.conversation_id))
            & or_(ReplyBatch.mode == "draft", ReplyBatch.id.not_in(select(active.c.batch_id))),
        ))
        .order_by((ReplyBatchItem.status == "processing").desc(), ReplyBatch.approved_at,
                  ReplyBatchItem.position)
        .limit(1)
        .with_for_update(of=(ReplyBatch, ReplyBatchItem), skip_locked=True)
    ).first()
    if row is None:
        # Customer erasure can cascade the final item without a worker finalizing it.
        empty = db.scalar(select(ReplyBatch).where(
            ReplyBatch.status == "running",
            ~exists().where(ReplyBatchItem.batch_id == ReplyBatch.id,
                            ReplyBatchItem.status.in_(("queued", "processing"))),
        ).limit(1).with_for_update(skip_locked=True))
        if empty is not None:
            empty.status = "completed"
        return empty is not None, None
    batch, item = row
    if batch.status == "running" and not db.scalar(select(User.is_active).where(User.id == batch.user_id)):
        end_batch(db, batch, "blocked", "owner_inactive")
    assert batch.approved_at is not None and batch.price_id is not None
    item.status = "processing"
    item.claim_token = uuid4()
    item.lease_until = now + LEASE
    item.attempts += 1
    return True, BatchClaim(
        batch.id, batch.user_id, item.conversation_id, item.claim_token, item.read_version,
        tuple(item.sources), batch.mode, batch.approved_at, batch.activation_at, batch.price_id,
    )


def owned_claim(db: Session, claim: BatchClaim) -> tuple[ReplyBatch, ReplyBatchItem] | None:
    batch = owner_batch(db, claim.user_id, claim.batch_id, lock=True)
    if batch is None:
        return None
    item = db.get(ReplyBatchItem, (claim.batch_id, claim.conversation_id), with_for_update=True)
    if item is None or item.claim_token != claim.token:
        return None
    return batch, item
