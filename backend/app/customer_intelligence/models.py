"""Append-only conversation ledger. A receipt also records an empty or rejected review."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.conversations.models import Conversation, Message
from app.db.base import Base


class IntelligenceJob(Base):
    """One durable work item per inbound message; the ledger owns the result."""

    __tablename__ = "customer_intelligence_jobs"

    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    transcript_hash: Mapped[str | None] = mapped_column(String(64))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"))
    claim_token: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            [Message.user_id, Message.conversation_id, Message.id],
            name="fk_intelligence_job_message",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "attempts >= 0 AND (claim_token IS NULL OR available_at IS NOT NULL)",
            name="ck_intelligence_job_queue_state",
        ),
        Index(
            "ix_intelligence_jobs_due", "available_at", "message_id",
            postgresql_where=text("available_at IS NOT NULL"),
        ),
        Index(
            "ix_intelligence_jobs_conversation_pending", "conversation_id",
            postgresql_where=text("available_at IS NOT NULL"),
        ),
    )


class IntelligenceEntry(Base):
    __tablename__ = "customer_intelligence_entries"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # The caller's V2 handle is not the inbox primary key. Keep both and the exact
    # source snapshot: completed transcripts can subsequently be replaced.
    message_id: Mapped[UUID | None]
    source_message_id: Mapped[str | None] = mapped_column(String(64))
    source_part: Mapped[str | None] = mapped_column(String(16))
    revision: Mapped[int | None] = mapped_column(BigInteger)
    speaker: Mapped[str | None] = mapped_column(String(16))
    source_text: Mapped[str | None] = mapped_column(Text)
    reply_to: Mapped[str | None] = mapped_column(String(64))
    issues: Mapped[list[str]] = mapped_column(ARRAY(Text))
    automatic_review_safe: Mapped[bool | None]
    reference_audit: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    # Earlier sends that could not fulfill quotations when this receipt was admitted.
    failed_delivery_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), server_default="{}")
    operation_count: Mapped[int] = mapped_column(SmallInteger)
    manual_request_id: Mapped[UUID | None]
    manual_city: Mapped[str | None] = mapped_column(String(64))
    manual_edit: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    inbox: Mapped[Message | None] = relationship(viewonly=True, lazy="raise")
    operations: Mapped[list["IntelligenceOperation"]] = relationship(
        order_by="IntelligenceOperation.ordinal", lazy="raise"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            [Conversation.user_id, Conversation.id],
            name="fk_intelligence_entry_conversation",
        ),
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            [Message.user_id, Message.conversation_id, Message.id],
            name="fk_intelligence_entry_message",
        ),
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "message_id",
            "source_part",
            "revision",
            name="uq_intelligence_entry_delivery",
        ),
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "source_message_id",
            "source_part",
            "revision",
            name="uq_intelligence_entry_citation",
        ),
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "manual_request_id",
            name="uq_intelligence_entry_manual",
        ),
        CheckConstraint(
            "position > 0 AND operation_count BETWEEN 0 AND 64", name="ck_intelligence_entry_bounds"
        ),
        CheckConstraint(
            "manual_edit IS NULL OR (manual_request_id IS NOT NULL AND manual_city IS NULL"
            " AND jsonb_typeof(manual_edit) = 'object')",
            name="ck_intelligence_entry_manual_edit",
        ),
        CheckConstraint(
            "(manual_request_id IS NOT NULL AND message_id IS NULL AND source_message_id IS NULL"
            " AND source_part IS NULL AND revision IS NULL AND speaker IS NULL AND source_text IS NULL"
            " AND reply_to IS NULL AND operation_count = 0 AND cardinality(issues) = 0)"
            " OR (manual_request_id IS NULL AND manual_city IS NULL AND message_id IS NOT NULL"
            " AND source_message_id IS NOT NULL AND source_text IS NOT NULL"
            " AND source_part IS NOT NULL AND source_part IN ('text', 'voice_transcript')"
            " AND revision IS NOT NULL AND revision > 0"
            " AND speaker IS NOT NULL AND speaker IN ('customer', 'salesperson'))",
            name="ck_intelligence_entry_source",
        ),
    )


class IntelligenceOperation(Base):
    __tablename__ = "customer_intelligence_operations"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    operation_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    position: Mapped[int] = mapped_column(BigInteger)
    ordinal: Mapped[int] = mapped_column(SmallInteger)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "position"],
            [
                IntelligenceEntry.user_id,
                IntelligenceEntry.conversation_id,
                IntelligenceEntry.position,
            ],
            name="fk_intelligence_operation_entry",
        ),
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "position",
            "ordinal",
            name="uq_intelligence_operation_order",
        ),
        CheckConstraint(
            "ordinal BETWEEN 0 AND 63 AND length(operation_key) = 64 AND jsonb_typeof(payload) = 'object'",
            name="ck_intelligence_operation_shape",
        ),
    )
