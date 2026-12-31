"""Track conversation assistance, its source messages and resolutions."""

import sqlalchemy as sa
from alembic import op

revision = "f18dc86a502e"
down_revision = "ab867c9431df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversation_assistance",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("opened_revision", sa.BigInteger(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_assistance_owner_conversation",
        ),
        sa.CheckConstraint(
            "opened_revision > 0 AND revision >= opened_revision", name="ck_assistance_revision"
        ),
        sa.CheckConstraint(
            "(resolved_at IS NULL) = (resolved_by IS NULL)"
            " AND (resolved_by IS NULL OR resolved_by = user_id)",
            name="ck_assistance_resolution",
        ),
    )
    op.create_index(
        "ix_assistance_owner_active",
        "conversation_assistance",
        ["user_id", "conversation_id"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_table(
        "conversation_assistance_triggers",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("reason", sa.String(40), primary_key=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversation_assistance.user_id", "conversation_assistance.conversation_id"],
            name="fk_assistance_trigger_state",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_assistance_trigger_owner_message",
        ),
        sa.CheckConstraint("revision > 0", name="ck_assistance_trigger_revision"),
    )
    op.create_index(
        "ix_assistance_triggers_episode",
        "conversation_assistance_triggers",
        ["user_id", "conversation_id", "revision"],
    )
    op.create_table(
        "conversation_assistance_resolutions",
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.BigInteger(), primary_key=True),
        sa.Column("opened_revision", sa.BigInteger(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversation_assistance.user_id", "conversation_assistance.conversation_id"],
            name="fk_assistance_resolution_state",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "opened_revision > 0 AND revision > opened_revision AND resolved_by = user_id",
            name="ck_assistance_resolution_history",
        ),
    )


def downgrade() -> None:
    op.drop_table("conversation_assistance_resolutions")
    op.drop_table("conversation_assistance_triggers")
    op.drop_table("conversation_assistance")
