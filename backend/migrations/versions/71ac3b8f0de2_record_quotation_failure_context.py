"""Keep the delivery status context used to validate each intelligence receipt."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "71ac3b8f0de2"
down_revision = "3c8c3b594e71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Prior receipts were admitted without excluding any failed deliveries.
    op.add_column(
        "customer_intelligence_entries",
        sa.Column(
            "failed_delivery_ids", postgresql.ARRAY(sa.Uuid()), nullable=False, server_default="{}"
        ),
    )


def downgrade() -> None:
    op.drop_column("customer_intelligence_entries", "failed_delivery_ids")
