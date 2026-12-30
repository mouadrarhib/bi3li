from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index, String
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
    claim_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int]
    message_id: Mapped[UUID | None]
    read_version: Mapped[int | None] = mapped_column(BigInteger)
    suggestion: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
