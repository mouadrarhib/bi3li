from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ReplyBatch(Base):
    __tablename__ = "reply_batches"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_reply_batch_owner"),
        Index("uq_reply_batch_active", "user_id", unique=True,
              postgresql_where=text("status = 'running'")),
        CheckConstraint("mode IN ('draft', 'send')", name="ck_reply_batch_mode"),
        CheckConstraint("status IN ('preview', 'running', 'completed', 'cancelled', 'blocked')",
                        name="ck_reply_batch_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_id: Mapped[int | None] = mapped_column(ForeignKey("ai_prices.id"))
    estimated_cost: Mapped[int] = mapped_column(BigInteger)
    truncated: Mapped[bool]
    reason: Mapped[str | None] = mapped_column(String(32))


class ReplyBatchItem(Base):
    __tablename__ = "reply_batch_items"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "batch_id"], ["reply_batches.user_id", "reply_batches.id"],
                             ondelete="CASCADE"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
                             ondelete="CASCADE"),
        Index("ix_reply_batch_items_claim", "lease_until",
              postgresql_where=text("status = 'processing'")),
        CheckConstraint("(claim_token IS NULL) = (lease_until IS NULL)", name="ck_reply_batch_item_lease"),
    )

    batch_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    position: Mapped[int]
    read_version: Mapped[int] = mapped_column(BigInteger)
    sources: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(default=0)
    claim_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
