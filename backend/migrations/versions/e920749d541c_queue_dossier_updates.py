"""Queue automatic dossier updates without duplicating intelligence receipts."""

import sqlalchemy as sa
from alembic import op

revision = "e920749d541c"
down_revision = "c4db0f3bc823"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_intelligence_jobs",
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("transcript_hash", sa.String(64)),
        sa.Column("available_at", sa.DateTime(timezone=True)),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(32)),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_intelligence_job_message",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND (claim_token IS NULL OR available_at IS NOT NULL)",
            name="ck_intelligence_job_queue_state",
        ),
    )
    op.create_index(
        "ix_intelligence_jobs_due", "customer_intelligence_jobs", ["available_at", "message_id"],
        postgresql_where=sa.text("available_at IS NOT NULL"),
    )
    op.create_index(
        "ix_intelligence_jobs_conversation_pending", "customer_intelligence_jobs",
        ["conversation_id"], postgresql_where=sa.text("available_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("customer_intelligence_jobs")
