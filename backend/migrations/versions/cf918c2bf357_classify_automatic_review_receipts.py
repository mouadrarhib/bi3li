"""Track whether a customer intelligence receipt has unresolved sending evidence."""

import sqlalchemy as sa
from alembic import op

revision = "cf918c2bf357"
down_revision = "b87f0d95ce71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("customer_intelligence_entries", sa.Column("automatic_review_safe", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("customer_intelligence_entries", "automatic_review_safe")
