"""Store resource recommendation impressions and salesperson decisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "72d70ccadf11"
down_revision = "6df1ea89f465"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resource_recommendation_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("suggested_resource_ids", postgresql.ARRAY(sa.Uuid()), nullable=False),
        sa.Column("selected_resource_ids", postgresql.ARRAY(sa.Uuid()), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_recommendation_review_source",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "outcome IN ('accepted', 'dismissed', 'replaced')",
            name="ck_recommendation_review_outcome",
        ),
        sa.CheckConstraint(
            """
            cardinality(suggested_resource_ids) BETWEEN 1 AND 5
            AND CASE
                WHEN outcome IS NULL OR outcome = 'dismissed'
                    THEN cardinality(selected_resource_ids) = 0
                WHEN outcome = 'accepted'
                    THEN cardinality(selected_resource_ids) > 0
                        AND selected_resource_ids <@ suggested_resource_ids
                ELSE NOT (selected_resource_ids <@ suggested_resource_ids)
            END
            """,
            name="ck_recommendation_review_selection",
        ),
    )
    op.create_index(
        "ix_recommendation_reviews_owner_created",
        "resource_recommendation_reviews",
        ["user_id", "created_at"],
    )
    op.create_index(
        "ix_recommendation_reviews_source",
        "resource_recommendation_reviews",
        ["user_id", "conversation_id", "message_id"],
    )


def downgrade() -> None:
    op.drop_table("resource_recommendation_reviews")
