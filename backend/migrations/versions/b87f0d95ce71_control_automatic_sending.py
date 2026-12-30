"""Control automatic sending.

Revision ID: b87f0d95ce71
Revises: abe71d5a4221
"""

import sqlalchemy as sa
from alembic import op

revision = "b87f0d95ce71"
down_revision = "abe71d5a4221"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("auto_send_started_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("auto_send_recipient", sa.String(15)))
    op.add_column("contacts", sa.Column("auto_send_withdrawn_at", sa.DateTime(timezone=True)))
    op.add_column("resource_items", sa.Column("automatic_use", sa.String(24)))
    op.create_table(
        "automatic_send_activity",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("conversation_id", sa.Uuid()),
        sa.Column("source_message_id", sa.Uuid()),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("user_id", "source_message_id", name="uq_auto_send_source"),
    )
    op.create_index(
        "ix_auto_send_activity_owner", "automatic_send_activity", ["user_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("automatic_send_activity")
    op.drop_column("resource_items", "automatic_use")
    op.drop_column("contacts", "auto_send_withdrawn_at")
    op.drop_column("users", "auto_send_recipient")
    op.drop_column("users", "auto_send_started_at")
