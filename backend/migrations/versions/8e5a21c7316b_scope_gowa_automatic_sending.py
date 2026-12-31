"""Require a separate owner/account activation for automatic GoWA dispatch."""

import sqlalchemy as sa
from alembic import op

revision = "8e5a21c7316b"
down_revision = "f2c3647a821e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("auto_send_gowa_account_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_users_auto_send_gowa_owner_account",
        "users",
        "whatsapp_accounts",
        ["id", "auto_send_gowa_account_id"],
        ["user_id", "id"],
    )


def downgrade() -> None:
    # Do not let an active GoWA opt-in become a Meta opt-in on downgrade.
    op.execute(
        "UPDATE users SET auto_send_started_at = NULL, auto_send_recipient = NULL "
        "WHERE auto_send_gowa_account_id IS NOT NULL"
    )
    op.drop_constraint("fk_users_auto_send_gowa_owner_account", "users", type_="foreignkey")
    op.drop_column("users", "auto_send_gowa_account_id")
