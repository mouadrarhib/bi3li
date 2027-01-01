"""Store short-lived GoWA pairing authorization for an owner session."""

import sqlalchemy as sa
from alembic import op

revision = "95c636e2a2a0"
down_revision = "6e2f230da214"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("whatsapp_accounts", sa.Column("gowa_pairing_session_id", sa.Uuid()))
    op.add_column(
        "whatsapp_accounts", sa.Column("gowa_pairing_expires_at", sa.DateTime(timezone=True))
    )
    op.create_foreign_key(
        "fk_whatsapp_accounts_gowa_pairing_session",
        "whatsapp_accounts",
        "user_sessions",
        ["gowa_pairing_session_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_whatsapp_accounts_gowa_pairing_session", "whatsapp_accounts", type_="foreignkey"
    )
    op.drop_column("whatsapp_accounts", "gowa_pairing_expires_at")
    op.drop_column("whatsapp_accounts", "gowa_pairing_session_id")
