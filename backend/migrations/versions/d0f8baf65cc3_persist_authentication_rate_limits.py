"""persist authentication rate limits

Revision ID: d0f8baf65cc3
Revises: 175948ab0cc0
Create Date: 2026-12-28 18:07:30.886147

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "d0f8baf65cc3"
down_revision: str | Sequence[str] | None = "175948ab0cc0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auth_rate_limits",
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("client_ip", sa.String(45), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("scope", "client_ip"),
    )
    op.create_index(
        op.f("ix_auth_rate_limits_expires_at"), "auth_rate_limits", ["expires_at"]
    )


def downgrade() -> None:
    op.drop_table("auth_rate_limits")
