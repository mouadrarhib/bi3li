"""Add session-bound push subscriptions and a transactional delivery queue."""

import sqlalchemy as sa
from alembic import op

revision = "60de6b4ab417"
down_revision = "8e5a21c7316b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_user_sessions_owner_id", "user_sessions", ["user_id", "id"])
    op.create_table(
        "push_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint", sa.String(512), nullable=False, unique=True),
        sa.Column("p256dh", sa.String(87), nullable=False),
        sa.Column("auth", sa.String(22), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["user_id", "session_id"], ["user_sessions.user_id", "user_sessions.id"],
            name="fk_push_subscription_session", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_push_subscription_owner"),
    )
    op.create_index("ix_push_subscriptions_session", "push_subscriptions", ["user_id", "session_id"])
    op.create_table(
        "push_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["user_id", "subscription_id"], ["push_subscriptions.user_id", "push_subscriptions.id"],
            name="fk_push_delivery_subscription", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_push_delivery_conversation", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("subscription_id", "kind", "source_id", name="uq_push_delivery_source"),
    )
    op.create_index("ix_push_deliveries_pending", "push_deliveries", ["created_at", "id"],
                    postgresql_where=sa.text("claimed_at IS NULL"))
    op.create_index("ix_push_deliveries_age", "push_deliveries", ["created_at"])
    op.create_index("ix_push_deliveries_conversation", "push_deliveries", ["user_id", "conversation_id"])
    op.execute("""
        CREATE FUNCTION queue_commercial_web_push() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.published_at IS NOT NULL AND NEW.active
               AND NEW.kind IN ('assistance', 'callback_due', 'overdue_action')
               AND (TG_OP = 'INSERT' OR OLD.published_at IS NULL) THEN
                INSERT INTO push_deliveries (user_id, subscription_id, conversation_id, source_id, kind)
                SELECT NEW.user_id, s.id, NEW.conversation_id, NEW.id, NEW.kind
                FROM push_subscriptions s
                WHERE s.user_id = NEW.user_id
                  AND (s.expires_at IS NULL OR s.expires_at > statement_timestamp())
                FOR KEY SHARE OF s
                ON CONFLICT ON CONSTRAINT uq_push_delivery_source DO NOTHING;
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER queue_commercial_web_push
        AFTER INSERT OR UPDATE OF published_at ON commercial_notifications
        FOR EACH ROW EXECUTE FUNCTION queue_commercial_web_push();
    """)
    op.execute("""
        CREATE FUNCTION revoke_session_web_push() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM push_subscriptions WHERE user_id = NEW.user_id AND session_id = NEW.id;
            RETURN NULL;
        END $$;
        CREATE TRIGGER revoke_session_web_push AFTER UPDATE OF revoked_at ON user_sessions
        FOR EACH ROW WHEN (NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL)
        EXECUTE FUNCTION revoke_session_web_push();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER revoke_session_web_push ON user_sessions")
    op.execute("DROP FUNCTION revoke_session_web_push()")
    op.execute("DROP TRIGGER queue_commercial_web_push ON commercial_notifications")
    op.execute("DROP FUNCTION queue_commercial_web_push()")
    op.drop_table("push_deliveries")
    op.drop_table("push_subscriptions")
    op.drop_constraint("uq_user_sessions_owner_id", "user_sessions", type_="unique")
