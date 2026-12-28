from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.conversations.models import MessageAttachment
from app.db.base import Base

TranscriptionStatus = Literal["pending", "processing", "completed", "failed"]


class MessageTranscription(Base):
    __tablename__ = "message_transcriptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "message_id", "attachment_id"],
            [MessageAttachment.user_id, MessageAttachment.message_id, MessageAttachment.id],
            name="fk_message_transcriptions_owner_message_attachment",
            ondelete="CASCADE",
        ),
        UniqueConstraint("attachment_id", name="uq_message_transcriptions_attachment"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_message_transcriptions_status",
        ),
        CheckConstraint("retry_count >= 0", name="ck_message_transcriptions_retries"),
        CheckConstraint("processing_duration >= 0", name="ck_message_transcriptions_duration"),
        CheckConstraint(
            "(status IN ('pending', 'processing')) = (available_at IS NOT NULL)"
            " AND (status = 'processing') = (claim_token IS NOT NULL)",
            name="ck_message_transcriptions_queue_state",
        ),
        Index(
            "ix_message_transcriptions_due",
            "available_at",
            "id",
            postgresql_where=text("available_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    message_id: Mapped[UUID]
    attachment_id: Mapped[UUID]
    transcription_text: Mapped[str | None] = mapped_column(Text)
    detected_language: Mapped[str | None] = mapped_column(Text)
    status: Mapped[TranscriptionStatus] = mapped_column(String(16), server_default="pending")
    model_name: Mapped[str] = mapped_column(String(64))
    processing_duration: Mapped[float | None] = mapped_column(Float)
    retry_count: Mapped[int] = mapped_column(server_default="0")
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Pending jobs hold their next attempt time; processing jobs hold their lease expiration.
    available_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    claim_token: Mapped[UUID | None]
