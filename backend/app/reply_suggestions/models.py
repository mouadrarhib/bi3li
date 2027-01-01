from datetime import datetime
from typing import Literal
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
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import text

from app.db.base import Base

JobStatus = Literal["idle", "queued", "waiting_transcription", "processing", "ready", "failed"]


class ReplyPreparation(Base):
    __tablename__ = "reply_preparations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('idle', 'queued', 'waiting_transcription', 'processing', 'ready', 'failed')",
            name="ck_reply_preparations_status",
        ),
        CheckConstraint(
            "(claim_token IS NULL) = (lease_until IS NULL)"
            " AND (status = 'ready') = (suggestion IS NOT NULL)",
            name="ck_reply_preparations_state",
        ),
        Index(
            "ix_reply_preparations_due",
            "available_at",
            postgresql_where=text("available_at IS NOT NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    generation: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[JobStatus] = mapped_column(String(24))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"))
    claim_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int]
    message_id: Mapped[UUID | None]
    read_version: Mapped[int | None] = mapped_column(BigInteger)
    suggestion: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    batch_draft: Mapped[bool] = mapped_column(server_default=text("false"))


class AutomaticSendActivity(Base):
    __tablename__ = "automatic_send_activity"
    __table_args__ = (
        UniqueConstraint("user_id", "source_message_id", name="uq_auto_send_source"),
        Index("ix_auto_send_activity_owner", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID | None]
    source_message_id: Mapped[UUID | None]
    outcome: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
