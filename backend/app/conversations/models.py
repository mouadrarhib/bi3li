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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from app.contacts.models import Contact
from app.db.base import Base
from app.whatsapp.models import WhatsAppAccount


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    whatsapp_account_id: Mapped[UUID]
    contact_id: Mapped[UUID]
    unread_count: Mapped[int] = mapped_column(default=0, server_default="0")
    read_version: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="open", server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_conversations_owner_id"),
        UniqueConstraint(
            "whatsapp_account_id", "contact_id", name="uq_conversations_account_contact"
        ),
        ForeignKeyConstraint(
            ["user_id", "whatsapp_account_id"],
            [WhatsAppAccount.user_id, WhatsAppAccount.id],
            name="fk_conversations_owner_account",
        ),
        ForeignKeyConstraint(
            ["user_id", "contact_id"],
            [Contact.user_id, Contact.id],
            name="fk_conversations_owner_contact",
        ),
        CheckConstraint("unread_count >= 0", name="ck_conversations_unread_count"),
        Index("ix_conversations_owner_contact", "user_id", "contact_id"),
        Index(
            "ix_conversations_owner_recent",
            "user_id",
            last_message_at.desc().nulls_last(),
            id.desc(),
        ),
        Index(
            "ix_conversations_owner_account_recent",
            "user_id",
            "whatsapp_account_id",
            last_message_at.desc().nulls_last(),
            id.desc(),
        ),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    whatsapp_message_id: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[UUID | None]
    direction: Mapped[str] = mapped_column(String(16))
    message_type: Mapped[str] = mapped_column(String(16))
    content: Mapped[str | None] = mapped_column(Text)
    reply_to_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(32))
    message_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider_metadata: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))

    @hybrid_property
    def is_historical(self) -> bool:
        return (self.provider_metadata or {}).get("history_recovered") is True

    @is_historical.inplace.expression
    @classmethod
    def _is_historical_expression(cls):
        return cls.provider_metadata["history_recovered"].as_boolean().is_(True)

    automatic_send_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "automatic_send_activity.id", name="fk_messages_automatic_send_id", ondelete="SET NULL"
        ),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_messages_owner_id"),
        UniqueConstraint("user_id", "conversation_id", "id", name="uq_messages_owner_thread_id"),
        UniqueConstraint("whatsapp_message_id", name="uq_messages_whatsapp_message_id"),
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "idempotency_key",
            name="uq_messages_owner_conversation_idempotency",
        ),
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            [Conversation.user_id, Conversation.id],
            name="fk_messages_owner_conversation",
        ),
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "reply_to_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_messages_owner_conversation_reply",
        ),
        CheckConstraint("direction IN ('inbound', 'outbound')", name="ck_messages_direction"),
        CheckConstraint(
            "message_type IN ('text', 'image', 'audio', 'video', 'document', 'template')",
            name="ck_messages_type",
        ),
        CheckConstraint("reply_to_id <> id", name="ck_messages_not_self_reply"),
        Index(
            "ix_messages_conversation_recent",
            "user_id",
            "conversation_id",
            message_timestamp.desc(),
            id.desc(),
        ),
        Index("ix_messages_conversation_reply", "user_id", "conversation_id", "reply_to_id"),
    )


class MessageStatus(Base):
    __tablename__ = "message_statuses"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    message_id: Mapped[UUID]
    status: Mapped[str] = mapped_column(String(32))
    event_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error_details: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "message_id"],
            [Message.user_id, Message.id],
            name="fk_message_statuses_owner_message",
        ),
        Index(
            "ix_message_statuses_owner_message_event",
            "user_id",
            "message_id",
            "event_timestamp",
            "id",
        ),
    )


class MessageAttachment(Base):
    __tablename__ = "message_attachments"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "message_id", "id", name="uq_message_attachments_owner_message_id"
        ),
        ForeignKeyConstraint(
            ["user_id", "message_id"],
            [Message.user_id, Message.id],
            name="fk_message_attachments_owner_message",
        ),
        CheckConstraint("file_size >= 0", name="ck_message_attachments_file_size"),
        Index("ix_message_attachments_owner_message", "user_id", "message_id", "id"),
        Index(
            "ix_message_attachments_download_due",
            "download_after",
            "id",
            postgresql_where=text("download_after IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    message_id: Mapped[UUID]
    media_id: Mapped[str | None] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(16))
    mime_type: Mapped[str | None] = mapped_column(String(255))
    filename: Mapped[str | None] = mapped_column(Text)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    storage_path: Mapped[str | None] = mapped_column(Text)
    download_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    download_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
