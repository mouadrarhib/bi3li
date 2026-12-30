"""Create the private vehicle resource library."""

import sqlalchemy as sa
from alembic import op

revision = "ccb714dac7be"
down_revision = "71ac3b8f0de2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vehicle_models",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("make", sa.String(100), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.UniqueConstraint("user_id", "id", name="uq_vehicle_models_owner_id"),
    )
    op.create_index(
        "uq_vehicle_models_owner_name",
        "vehicle_models",
        ["user_id", sa.text("lower(make)"), sa.text("lower(model)")],
        unique=True,
    )
    op.create_table(
        "resources",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("vehicle_model_id", sa.Uuid()),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_resources_owner_id"),
        sa.ForeignKeyConstraint(
            ["user_id", "vehicle_model_id"],
            ["vehicle_models.user_id", "vehicle_models.id"],
            name="fk_resources_owned_vehicle_model",
        ),
    )
    op.create_index("ix_resources_owner_vehicle", "resources", ["user_id", "vehicle_model_id"])
    op.create_index("ix_resources_owner_created", "resources", ["user_id", "created_at", "id"])

    op.create_table(
        "resource_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200)),
        sa.Column("language", sa.String(16)),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text()),
        sa.Column("mime_type", sa.String(64)),
        sa.Column("filename", sa.String(255)),
        sa.Column("size_bytes", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "resource_id"],
            ["resources.user_id", "resources.id"],
            name="fk_resource_items_owned_resource",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "kind IN ('text', 'audio', 'photo', 'video', 'document')", name="ck_resource_items_kind"
        ),
        sa.CheckConstraint(
            "language IN ('darija', 'arabizi', 'fr')", name="ck_resource_items_language"
        ),
        sa.CheckConstraint(
            "visibility IN ('internal', 'customer_facing')", name="ck_resource_items_visibility"
        ),
        sa.CheckConstraint("position >= 0", name="ck_resource_items_position"),
        sa.CheckConstraint(
            "(kind = 'text' AND text IS NOT NULL AND mime_type IS NULL AND filename IS NULL "
            "AND size_bytes IS NULL) OR "
            "(kind <> 'text' AND text IS NULL AND mime_type IS NOT NULL AND filename IS NOT NULL "
            "AND size_bytes IS NOT NULL AND size_bytes > 0)",
            name="ck_resource_items_payload",
        ),
    )
    op.create_index(
        "ix_resource_items_order",
        "resource_items",
        ["user_id", "resource_id", "position", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_table("resource_items")
    op.drop_table("resources")
    op.drop_table("vehicle_models")
