"""Add the recovery dispatch hold and uncertain send review records."""

import sqlalchemy as sa
from alembic import op

revision = "d74cbca14621"
down_revision = "58ba5c41f92a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operations_recovery_hold",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("approved_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.CheckConstraint("id = 1", name="ck_operations_recovery_singleton"),
    )
    op.create_table(
        "operations_send_reviews",
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("disposition", sa.String(32), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )


def downgrade() -> None:
    op.drop_table("operations_send_reviews")
    op.drop_table("operations_recovery_hold")
