"""Link automatic gallery messages to their shared sending activity."""

import sqlalchemy as sa
from alembic import op

revision = "ce8fb5bf7a31"
down_revision = "cf918c2bf357"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("automatic_send_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_messages_automatic_send_id",
        "messages",
        "automatic_send_activity",
        ["automatic_send_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_messages_automatic_send_id", "messages", ["automatic_send_id"])


def downgrade() -> None:
    op.drop_index("ix_messages_automatic_send_id", table_name="messages")
    op.drop_constraint("fk_messages_automatic_send_id", "messages", type_="foreignkey")
    op.drop_column("messages", "automatic_send_id")
