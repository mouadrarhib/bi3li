from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ConversationAssistance(Base):
    __tablename__ = "conversation_assistance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_assistance_owner_conversation",
        ),
        CheckConstraint(
            "opened_revision > 0 AND revision >= opened_revision", name="ck_assistance_revision"
        ),
        CheckConstraint(
            "(resolved_at IS NULL) = (resolved_by IS NULL)"
            " AND (resolved_by IS NULL OR resolved_by = user_id)",
            name="ck_assistance_resolution",
        ),
        Index(
            "ix_assistance_owner_active",
            "user_id",
            "conversation_id",
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    opened_revision: Mapped[int] = mapped_column(BigInteger)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))


class AssistanceTrigger(Base):
    __tablename__ = "conversation_assistance_triggers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversation_assistance.user_id", "conversation_assistance.conversation_id"],
            name="fk_assistance_trigger_state",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_assistance_trigger_owner_message",
        ),
        CheckConstraint("revision > 0", name="ck_assistance_trigger_revision"),
        Index("ix_assistance_triggers_episode", "user_id", "conversation_id", "revision"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    reason: Mapped[str] = mapped_column(String(40), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AssistanceResolution(Base):
    __tablename__ = "conversation_assistance_resolutions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversation_assistance.user_id", "conversation_assistance.conversation_id"],
            name="fk_assistance_resolution_state",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "opened_revision > 0 AND revision > opened_revision AND resolved_by = user_id",
            name="ck_assistance_resolution_history",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opened_revision: Mapped[int] = mapped_column(BigInteger)
    resolved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
