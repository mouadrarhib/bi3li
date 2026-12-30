"""Add vehicle model archiving and private covers."""

import sqlalchemy as sa
from alembic import op

revision = "ac1f83b702df"
down_revision = "ccb714dac7be"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "vehicle_models",
        sa.Column("archived", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("vehicle_models", sa.Column("cover_id", sa.Uuid()))
    op.add_column("vehicle_models", sa.Column("cover_mime_type", sa.String(64)))
    op.create_unique_constraint("vehicle_models_cover_id_key", "vehicle_models", ["cover_id"])
    op.create_check_constraint(
        "ck_vehicle_models_cover",
        "vehicle_models",
        "(cover_id IS NULL AND cover_mime_type IS NULL) OR "
        "(cover_id IS NOT NULL AND cover_mime_type IS NOT NULL "
        "AND cover_mime_type IN ('image/jpeg', 'image/png'))",
    )


def downgrade() -> None:
    op.drop_constraint("ck_vehicle_models_cover", "vehicle_models", type_="check")
    op.drop_constraint("vehicle_models_cover_id_key", "vehicle_models", type_="unique")
    op.drop_column("vehicle_models", "cover_mime_type")
    op.drop_column("vehicle_models", "cover_id")
    op.drop_column("vehicle_models", "archived")
