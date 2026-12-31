"""Add default-Meta account bindings and GoWA event reconciliation state."""

import sqlalchemy as sa
from alembic import op

revision = "f2c3647a821e"
down_revision = "6a5d173cb404"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_accounts",
        sa.Column("provider", sa.String(8), server_default="meta", nullable=False),
    )
    op.add_column("whatsapp_accounts", sa.Column("gowa_jid", sa.String(255)))
    op.create_unique_constraint(None, "whatsapp_accounts", ["gowa_jid"])
    op.create_check_constraint(
        "ck_whatsapp_accounts_provider_binding",
        "whatsapp_accounts",
        "(provider = 'meta' AND gowa_jid IS NULL) OR (provider = 'gowa' AND gowa_jid IS NOT NULL)",
    )
    op.create_table(
        "gowa_contact_aliases",
        sa.Column("account_id", sa.Uuid(), primary_key=True),
        sa.Column("identity", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("contact_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "account_id"],
            ["whatsapp_accounts.user_id", "whatsapp_accounts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "contact_id"],
            ["contacts.user_id", "contacts.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "gowa_webhook_deliveries",
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("whatsapp_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("body_digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "gowa_pending_receipts",
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("whatsapp_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("provider_id", sa.String(69), primary_key=True),
        sa.Column("status", sa.String(16), primary_key=True),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(sa.text("SELECT EXISTS(SELECT 1 FROM whatsapp_accounts WHERE provider = 'gowa')"))
        .scalar()
    ):
        raise RuntimeError(
            "Disable GoWA by configuration; downgrade cannot discard active or historical GoWA bindings."
        )
    op.drop_table("gowa_pending_receipts")
    op.drop_table("gowa_webhook_deliveries")
    op.drop_table("gowa_contact_aliases")
    op.drop_constraint("ck_whatsapp_accounts_provider_binding", "whatsapp_accounts", type_="check")
    op.drop_column("whatsapp_accounts", "gowa_jid")
    op.drop_column("whatsapp_accounts", "provider")
