"""Add optional descriptions to resource library entries."""

import sqlalchemy as sa
from alembic import op

revision = "6df1ea89f465"
down_revision = "d23ea67ff418"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resources", sa.Column("description", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("resources", "description")
