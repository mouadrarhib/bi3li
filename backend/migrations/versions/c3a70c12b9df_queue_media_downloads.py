"""Queue inbound media downloads on existing message attachments."""

import sqlalchemy as sa
from alembic import op

revision = "c3a70c12b9df"
down_revision = "5c27d983c1fb"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "message_attachments",
        sa.Column("download_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("message_attachments", sa.Column("download_after", sa.DateTime(timezone=True)))
    op.execute("""
        UPDATE message_attachments AS attachment
        SET download_after = now()
        FROM messages AS message
        WHERE attachment.user_id = message.user_id AND attachment.message_id = message.id
          AND message.direction = 'inbound' AND attachment.storage_path IS NULL
          AND attachment.media_id IS NOT NULL
          AND attachment.media_type IN ('image', 'document', 'audio', 'video')
    """)
    op.create_index(
        "ix_message_attachments_download_due",
        "message_attachments",
        ["download_after", "id"],
        postgresql_where=sa.text("download_after IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_message_attachments_download_due", table_name="message_attachments")
    op.drop_column("message_attachments", "download_after")
    op.drop_column("message_attachments", "download_attempts")
