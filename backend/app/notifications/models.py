from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CommercialNotification(Base):
    __tablename__ = "commercial_notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_notifications_owner_conversation", ondelete="CASCADE",
        ),
        UniqueConstraint(
            "user_id", "conversation_id", "record_id", "occurrence",
            name="uq_notifications_source_occurrence",
        ),
        CheckConstraint("occurrence > 0", name="ck_notifications_occurrence"),
        CheckConstraint(
            "(read_at IS NULL OR published_at IS NOT NULL)"
            " AND (published_at IS NULL OR published_at >= scheduled_for)",
            name="ck_notifications_publication",
        ),
        Index("ix_notifications_due", "scheduled_for", "id",
              postgresql_where=text("active AND published_at IS NULL")),
        Index("ix_notifications_inbox", "user_id", text("published_at DESC"), text("id DESC"),
              postgresql_where=text("published_at IS NOT NULL")),
        Index("ix_notifications_unread", "user_id",
              postgresql_where=text("published_at IS NOT NULL AND read_at IS NULL")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    record_id: Mapped[str] = mapped_column(String(80))
    occurrence: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str | None] = mapped_column(String(120))
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    call_status: Mapped[str | None] = mapped_column(String(16))
