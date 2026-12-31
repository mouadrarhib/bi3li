"""Suppress delayed webhook replays after an approved customer erasure."""

import sqlalchemy as sa
from alembic import op

revision = "58ba5c41f92a"
down_revision = "9bb3e6e417a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "erased_deliveries",
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("suppress_until", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("erased_deliveries")
