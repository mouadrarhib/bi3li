"""Add owner-approved reply batches and inbox batch drafts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "6e2f230da214"
down_revision = "60de6b4ab417"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reply_preparations", sa.Column("batch_draft", sa.Boolean(), nullable=False,
                                                  server_default=sa.false()))
    op.create_table(
        "reply_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("activation_at", sa.DateTime(timezone=True)),
        sa.Column("price_id", sa.BigInteger(), sa.ForeignKey("ai_prices.id")),
        sa.Column("estimated_cost", sa.BigInteger(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.UniqueConstraint("user_id", "id", name="uq_reply_batch_owner"),
        sa.CheckConstraint("mode IN ('draft', 'send')", name="ck_reply_batch_mode"),
        sa.CheckConstraint("status IN ('preview', 'running', 'completed', 'cancelled', 'blocked')",
                           name="ck_reply_batch_status"),
    )
    op.create_index("uq_reply_batch_active", "reply_batches", ["user_id"], unique=True,
                    postgresql_where=sa.text("status = 'running'"))
    op.create_table(
        "reply_batch_items",
        sa.Column("batch_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("read_version", sa.BigInteger(), nullable=False),
        sa.Column("sources", ARRAY(sa.Uuid()), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["user_id", "batch_id"], ["reply_batches.user_id", "reply_batches.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id", "conversation_id"],
                                ["conversations.user_id", "conversations.id"], ondelete="CASCADE"),
        sa.CheckConstraint("(claim_token IS NULL) = (lease_until IS NULL)", name="ck_reply_batch_item_lease"),
    )
    op.create_index("ix_reply_batch_items_claim", "reply_batch_items", ["lease_until"],
                    postgresql_where=sa.text("status = 'processing'"))


def downgrade():
    op.drop_table("reply_batch_items")
    op.drop_table("reply_batches")
    op.drop_column("reply_preparations", "batch_draft")
