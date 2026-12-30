"""Prepare replies in background.

Revision ID: abe71d5a4221
Revises: 72d70ccadf11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "abe71d5a4221"
down_revision = "72d70ccadf11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("auto_prepare_replies", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "reply_preparations",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True)),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Uuid()),
        sa.Column("read_version", sa.BigInteger()),
        sa.Column("suggestion", postgresql.JSONB(none_as_null=True)),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('idle', 'queued', 'waiting_transcription', 'processing', 'ready', 'failed')",
            name="ck_reply_preparations_status",
        ),
        sa.CheckConstraint(
            "(claim_token IS NULL) = (lease_until IS NULL)"
            " AND (status = 'ready') = (suggestion IS NOT NULL)",
            name="ck_reply_preparations_state",
        ),
    )
    op.create_index(
        "ix_reply_preparations_due",
        "reply_preparations",
        ["available_at"],
        postgresql_where=sa.text("available_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("reply_preparations")
    op.drop_column("users", "auto_prepare_replies")
