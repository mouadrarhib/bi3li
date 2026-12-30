"""Persist favorites, archives, remembered vehicles and resource send history."""

import sqlalchemy as sa
from alembic import op

revision = "d23ea67ff418"
down_revision = "ac1f83b702df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("archived", "favorite"):
        op.add_column(
            "resources", sa.Column(column, sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    op.create_index(
        "ix_resources_owner_category", "resources", ["user_id", sa.text("lower(category)")]
    )
    op.create_table(
        "conversation_resource_vehicles",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("vehicle_model_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_resource_vehicle_conversation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "vehicle_model_id"],
            ["vehicle_models.user_id", "vehicle_models.id"],
            name="fk_resource_vehicle_model",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_resource_vehicle_owner_model",
        "conversation_resource_vehicles",
        ["user_id", "vehicle_model_id"],
    )
    op.create_table(
        "message_resource_items",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("resource_item_id", sa.Uuid(), primary_key=True),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_message_resource_item_message",
            ondelete="CASCADE",
        ),
    )
    op.execute("""
        INSERT INTO message_resource_items (user_id, conversation_id, message_id, resource_item_id)
        SELECT user_id, conversation_id, id,
            (provider_metadata #>> '{upload,resource_item_id}')::uuid
        FROM messages
        WHERE direction = 'outbound'
          AND provider_metadata #>> '{upload,resource_item_id}'
              ~ '^[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}$'
    """)
    op.create_index(
        "ix_message_resource_items_owner_item",
        "message_resource_items",
        ["user_id", "resource_item_id"],
    )


def downgrade() -> None:
    op.drop_table("message_resource_items")
    op.drop_table("conversation_resource_vehicles")
    op.drop_index("ix_resources_owner_category", table_name="resources")
    op.drop_column("resources", "favorite")
    op.drop_column("resources", "archived")
