"""Add owner-scoped customer labels and contact assignments."""

import sqlalchemy as sa
from alembic import op

revision = "ab867c9431df"
down_revision = "e920749d541c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_labels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("normalized_name", sa.String(240, collation="C"), nullable=False),
        sa.Column("color", sa.String(16), nullable=False),
        sa.UniqueConstraint("user_id", "id", name="uq_customer_labels_owner_id"),
        sa.UniqueConstraint("user_id", "normalized_name", name="uq_customer_labels_owner_name"),
        sa.CheckConstraint(
            "normalized_name <> 'assistance humaine'", name="ck_customer_labels_reserved_name"
        ),
    )
    op.create_table(
        "contact_labels",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("contact_id", sa.Uuid(), primary_key=True),
        sa.Column("label_id", sa.Uuid(), primary_key=True),
        sa.ForeignKeyConstraint(
            ["user_id", "contact_id"],
            ["contacts.user_id", "contacts.id"],
            name="fk_contact_labels_owner_contact",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "label_id"],
            ["customer_labels.user_id", "customer_labels.id"],
            name="fk_contact_labels_owner_label",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_contact_labels_owner_label_contact",
        "contact_labels",
        ["user_id", "label_id", "contact_id"],
    )


def downgrade() -> None:
    op.drop_table("contact_labels")
    op.drop_table("customer_labels")
