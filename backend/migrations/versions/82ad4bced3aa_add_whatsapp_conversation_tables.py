"""add WhatsApp conversation tables

Revision ID: 82ad4bced3aa
Revises: d0f8baf65cc3
Create Date: 2026-12-28 18:46:48.321537

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "82ad4bced3aa"
down_revision: str | Sequence[str] | None = "d0f8baf65cc3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("whatsapp_id", sa.String(255), nullable=False),
        sa.Column("phone_number", sa.String(32), nullable=False),
        sa.Column("profile_name", sa.String(255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "id", name="uq_contacts_owner_id"),
        sa.UniqueConstraint("user_id", "whatsapp_id", name="uq_contacts_owner_whatsapp_id"),
    )
    op.create_table(
        "whatsapp_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("phone_number", sa.String(32), nullable=False),
        sa.Column("phone_number_id", sa.String(255), nullable=False),
        sa.Column("waba_id", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone_number_id", name="uq_whatsapp_accounts_phone_number_id"),
        sa.UniqueConstraint("user_id", "id", name="uq_whatsapp_accounts_owner_id"),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("whatsapp_account_id", sa.Uuid(), nullable=False),
        sa.Column("contact_id", sa.Uuid(), nullable=False),
        sa.Column("unread_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(32), server_default="open", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("unread_count >= 0", name="ck_conversations_unread_count"),
        sa.ForeignKeyConstraint(
            ["user_id", "contact_id"],
            ["contacts.user_id", "contacts.id"],
            name="fk_conversations_owner_contact",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "whatsapp_account_id"],
            ["whatsapp_accounts.user_id", "whatsapp_accounts.id"],
            name="fk_conversations_owner_account",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "id", name="uq_conversations_owner_id"),
        sa.UniqueConstraint(
            "whatsapp_account_id", "contact_id", name="uq_conversations_account_contact"
        ),
    )
    op.create_index("ix_conversations_owner_contact", "conversations", ["user_id", "contact_id"])
    op.create_index(
        "ix_conversations_owner_recent",
        "conversations",
        ["user_id", sa.text("last_message_at DESC NULLS LAST"), sa.text("id DESC")],
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("whatsapp_message_id", sa.Text(), nullable=True),
        sa.Column("direction", sa.String(16), nullable=False),
        sa.Column("message_type", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("reply_to_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("message_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_metadata", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("direction IN ('inbound', 'outbound')", name="ck_messages_direction"),
        sa.CheckConstraint(
            "message_type IN ('text', 'image', 'audio', 'video', 'document', 'template')",
            name="ck_messages_type",
        ),
        sa.CheckConstraint("reply_to_id <> id", name="ck_messages_not_self_reply"),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "reply_to_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_messages_owner_conversation_reply",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_messages_owner_conversation",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "conversation_id", "id", name="uq_messages_owner_thread_id"),
        sa.UniqueConstraint("user_id", "id", name="uq_messages_owner_id"),
        sa.UniqueConstraint("whatsapp_message_id", name="uq_messages_whatsapp_message_id"),
    )
    op.create_index(
        "ix_messages_conversation_recent",
        "messages",
        ["user_id", "conversation_id", sa.text("message_timestamp DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_messages_conversation_reply", "messages", ["user_id", "conversation_id", "reply_to_id"]
    )
    op.create_table(
        "message_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("media_id", sa.String(255), nullable=True),
        sa.Column("media_type", sa.String(16), nullable=False),
        sa.Column("mime_type", sa.String(255), nullable=True),
        sa.Column("filename", sa.Text(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("storage_path", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("file_size >= 0", name="ck_message_attachments_file_size"),
        sa.ForeignKeyConstraint(
            ["user_id", "message_id"],
            ["messages.user_id", "messages.id"],
            name="fk_message_attachments_owner_message",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_message_attachments_owner_message",
        "message_attachments",
        ["user_id", "message_id", "id"],
    )
    op.create_table(
        "message_statuses",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_details", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "message_id"],
            ["messages.user_id", "messages.id"],
            name="fk_message_statuses_owner_message",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_message_statuses_owner_message_event",
        "message_statuses",
        ["user_id", "message_id", "event_timestamp", "id"],
    )


def downgrade() -> None:
    op.drop_table("message_statuses")
    op.drop_table("message_attachments")
    op.drop_table("messages")
    op.drop_table("conversations")
    op.drop_table("whatsapp_accounts")
    op.drop_table("contacts")
