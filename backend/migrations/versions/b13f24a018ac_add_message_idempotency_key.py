"""Add a conversation-scoped key for outbound message requests."""

import sqlalchemy as sa
from alembic import op

revision = "b13f24a018ac"
down_revision = "82ad4bced3aa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("idempotency_key", sa.Uuid(), nullable=True))
    op.create_unique_constraint(
        "uq_messages_owner_conversation_idempotency",
        "messages",
        ["user_id", "conversation_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_messages_owner_conversation_idempotency", "messages", type_="unique")
    op.drop_column("messages", "idempotency_key")
