"""Record owner-scoped V2 reviews, evidence revisions and manual changes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "3c8c3b594e71"
down_revision = "e3a1bf72c906"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_intelligence_entries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("message_id", sa.Uuid()),
        sa.Column("source_message_id", sa.String(64)),
        sa.Column("source_part", sa.String(16)),
        sa.Column("revision", sa.BigInteger()),
        sa.Column("speaker", sa.String(16)),
        sa.Column("source_text", sa.Text()),
        sa.Column("reply_to", sa.String(64)),
        sa.Column("issues", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("operation_count", sa.SmallInteger(), nullable=False),
        sa.Column("manual_request_id", sa.Uuid()),
        sa.Column("manual_city", sa.String(64)),
        sa.PrimaryKeyConstraint("user_id", "conversation_id", "position"),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_intelligence_entry_conversation",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_intelligence_entry_message",
        ),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "message_id",
            "source_part",
            "revision",
            name="uq_intelligence_entry_delivery",
        ),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "source_message_id",
            "source_part",
            "revision",
            name="uq_intelligence_entry_citation",
        ),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "manual_request_id",
            name="uq_intelligence_entry_manual",
        ),
        sa.CheckConstraint(
            "position > 0 AND operation_count BETWEEN 0 AND 64", name="ck_intelligence_entry_bounds"
        ),
        sa.CheckConstraint(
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
    op.create_table(
        "customer_intelligence_operations",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("operation_key", sa.String(64), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "conversation_id", "operation_key"),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "position"],
            [
                "customer_intelligence_entries.user_id",
                "customer_intelligence_entries.conversation_id",
                "customer_intelligence_entries.position",
            ],
            name="fk_intelligence_operation_entry",
        ),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "position",
            "ordinal",
            name="uq_intelligence_operation_order",
        ),
        sa.CheckConstraint(
            "ordinal BETWEEN 0 AND 63 AND length(operation_key) = 64 AND jsonb_typeof(payload) = 'object'",
            name="ck_intelligence_operation_shape",
        ),
    )


def downgrade() -> None:
    op.drop_table("customer_intelligence_operations")
    op.drop_table("customer_intelligence_entries")
