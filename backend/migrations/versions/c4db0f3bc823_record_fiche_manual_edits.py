"""Record manual field edits in the existing intelligence ledger."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "c4db0f3bc823"
down_revision = "a367c8f53d12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("customer_intelligence_entries", sa.Column("manual_edit", JSONB()))
    op.create_check_constraint(
        "ck_intelligence_entry_manual_edit",
        "customer_intelligence_entries",
        "manual_edit IS NULL OR (manual_request_id IS NOT NULL AND manual_city IS NULL"
        " AND jsonb_typeof(manual_edit) = 'object')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_intelligence_entry_manual_edit", "customer_intelligence_entries", type_="check"
    )
    op.drop_column("customer_intelligence_entries", "manual_edit")
