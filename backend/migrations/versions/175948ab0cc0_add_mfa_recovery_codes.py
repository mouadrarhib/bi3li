"""add mfa recovery codes

Revision ID: 175948ab0cc0
Revises: 33f8738698a7
Create Date: 2026-12-28 17:57:02.931880

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "175948ab0cc0"
down_revision: str | Sequence[str] | None = "33f8738698a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recovery_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "code_hash", name="uq_recovery_codes_user_code_hash"),
    )
    op.add_column(
        "login_challenges",
        sa.Column("is_recovery", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "login_challenges", sa.Column("recovery_encrypted_secret", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("login_challenges", "recovery_encrypted_secret")
    op.drop_column("login_challenges", "is_recovery")
    op.drop_table("recovery_codes")
