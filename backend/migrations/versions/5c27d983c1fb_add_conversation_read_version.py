"""Add an unread version and a recent-conversations index for account filters."""

import sqlalchemy as sa
from alembic import op

revision = "5c27d983c1fb"
down_revision = "b13f24a018ac"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("read_version", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_index(
        "ix_conversations_owner_account_recent",
        "conversations",
        [
            "user_id",
            "whatsapp_account_id",
            sa.text("last_message_at DESC NULLS LAST"),
            sa.text("id DESC"),
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_owner_account_recent", table_name="conversations")
    op.drop_column("conversations", "read_version")
