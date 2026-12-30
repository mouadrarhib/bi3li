"""Keep the original completion and local reference changes on normalized receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a367c8f53d12"
down_revision = "ce8fb5bf7a31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("customer_intelligence_entries", sa.Column("reference_audit", JSONB()))


def downgrade() -> None:
    op.drop_column("customer_intelligence_entries", "reference_audit")
