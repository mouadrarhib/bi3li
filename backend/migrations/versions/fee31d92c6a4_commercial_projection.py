"""Add the rebuildable commercial projection and transactional invalidation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "fee31d92c6a4"
down_revision = "f18dc86a502e"
branch_labels = None
depends_on = None

LEDGER_TABLES = {
    "entries": "customer_intelligence_entries",
    "operations": "customer_intelligence_operations",
}
TRANSITIONS = {
    "insert": "NEW TABLE AS commercial_new",
    "update": "NEW TABLE AS commercial_new OLD TABLE AS commercial_old",
    "delete": "OLD TABLE AS commercial_old",
}


def upgrade():
    op.create_table(
        "commercial_projections",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Uuid(), nullable=False),
        sa.Column("built_generation", sa.Uuid(), nullable=True),
        sa.Column("format", sa.Integer(), nullable=True),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("refresh_after", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("user_id", "conversation_id"),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_commercial_projection_conversation", ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "(payload IS NULL AND built_generation IS NULL AND format IS NULL)"
            " OR (payload IS NOT NULL AND built_generation IS NOT NULL AND format IS NOT NULL)",
            name="ck_commercial_projection_payload",
        ),
        sa.CheckConstraint(
            "payload IS NULL OR (jsonb_typeof(payload->'revision') = 'number'"
            " AND jsonb_typeof(payload->'projects') = 'array'"
            " AND jsonb_typeof(payload->'actions') = 'array') IS TRUE",
            name="ck_commercial_projection_shape",
        ),
    )
    op.create_index(
        "ix_commercial_projection_ready", "commercial_projections",
        ["refresh_after", "user_id", "conversation_id"],
        postgresql_where=sa.text("refresh_after IS NOT NULL"),
    )
    # A transaction changes the source and its generation together. No replay runs in a writer.
    op.execute("""
        CREATE FUNCTION commercial_invalidate_ledger() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE changes text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                changes := 'SELECT DISTINCT user_id, conversation_id FROM commercial_new';
            ELSIF TG_OP = 'DELETE' THEN
                changes := 'SELECT DISTINCT user_id, conversation_id FROM commercial_old';
            ELSE
                changes := 'SELECT user_id, conversation_id FROM commercial_old UNION '
                           'SELECT user_id, conversation_id FROM commercial_new';
            END IF;
            EXECUTE 'INSERT INTO commercial_projections '
                    '(user_id, conversation_id, generation, refresh_after) '
                    'SELECT s.user_id, s.conversation_id, gen_random_uuid(), clock_timestamp() '
                    'FROM (' || changes || ') s JOIN conversations c '
                    'ON (c.user_id,c.id) = (s.user_id,s.conversation_id) '
                    'ORDER BY s.user_id, s.conversation_id '
                    'ON CONFLICT (user_id, conversation_id) DO UPDATE '
                    'SET generation = EXCLUDED.generation, refresh_after = EXCLUDED.refresh_after';
            RETURN NULL;
        END $$;
    """)
    for name, table in LEDGER_TABLES.items():
        for operation, transition in TRANSITIONS.items():
            op.execute(
                f"CREATE TRIGGER commercial_{name}_{operation} AFTER {operation} ON {table} "
                f"REFERENCING {transition} FOR EACH STATEMENT "
                "EXECUTE FUNCTION commercial_invalidate_ledger()"
            )
    op.execute("""
        CREATE FUNCTION commercial_invalidate_message() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO commercial_projections
                (user_id, conversation_id, generation, refresh_after)
            VALUES (NEW.user_id, NEW.conversation_id, gen_random_uuid(), clock_timestamp())
            ON CONFLICT (user_id, conversation_id) DO UPDATE
            SET generation = EXCLUDED.generation, refresh_after = EXCLUDED.refresh_after;
            RETURN NULL;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER commercial_message_changed
        AFTER UPDATE OF message_timestamp, direction, status ON messages
        FOR EACH ROW WHEN (
            OLD.message_timestamp IS DISTINCT FROM NEW.message_timestamp
            OR OLD.direction IS DISTINCT FROM NEW.direction
            OR (NEW.direction = 'outbound' AND
                (OLD.status IN ('sent', 'delivered', 'read')) IS DISTINCT FROM
                (NEW.status IN ('sent', 'delivered', 'read')))
        )
        EXECUTE FUNCTION commercial_invalidate_message()
    """)


def downgrade():
    op.execute("DROP TRIGGER commercial_message_changed ON messages")
    for name, table in LEDGER_TABLES.items():
        for operation in TRANSITIONS:
            op.execute(f"DROP TRIGGER commercial_{name}_{operation} ON {table}")
    op.execute("DROP FUNCTION commercial_invalidate_message()")
    op.execute("DROP FUNCTION commercial_invalidate_ledger()")
    op.drop_table("commercial_projections")
