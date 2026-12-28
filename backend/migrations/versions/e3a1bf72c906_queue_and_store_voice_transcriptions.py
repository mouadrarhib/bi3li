"""Queue and store incoming WhatsApp voice transcriptions."""

import sqlalchemy as sa
from alembic import op

revision = "e3a1bf72c906"
down_revision = "c3a70c12b9df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_message_attachments_owner_message_id",
        "message_attachments",
        ["user_id", "message_id", "id"],
    )
    op.create_table(
        "message_transcriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("attachment_id", sa.Uuid(), nullable=False),
        sa.Column("transcription_text", sa.Text()),
        sa.Column("detected_language", sa.Text()),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("model_name", sa.String(64), nullable=False),
        sa.Column("processing_duration", sa.Float()),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("claim_token", sa.Uuid()),
        sa.CheckConstraint(
            "(status IN ('pending', 'processing')) = (available_at IS NOT NULL)"
            " AND (status = 'processing') = (claim_token IS NOT NULL)",
            name="ck_message_transcriptions_queue_state",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_message_transcriptions_status",
        ),
        sa.CheckConstraint("processing_duration >= 0", name="ck_message_transcriptions_duration"),
        sa.CheckConstraint("retry_count >= 0", name="ck_message_transcriptions_retries"),
        sa.ForeignKeyConstraint(
            ["user_id", "message_id", "attachment_id"],
            [
                "message_attachments.user_id",
                "message_attachments.message_id",
                "message_attachments.id",
            ],
            name="fk_message_transcriptions_owner_message_attachment",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("attachment_id", name="uq_message_transcriptions_attachment"),
    )
    op.create_index(
        "ix_message_transcriptions_due",
        "message_transcriptions",
        ["available_at", "id"],
        postgresql_where=sa.text("available_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("message_transcriptions")
    op.drop_constraint(
        "uq_message_attachments_owner_message_id", "message_attachments", type_="unique"
    )
