"""Store in-app notification occurrences and publish transactional changes."""

import sqlalchemy as sa
from alembic import op

revision = "9bb3e6e417a1"
down_revision = "fee31d92c6a4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "commercial_notifications",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("record_id", sa.String(80), nullable=False),
        sa.Column("occurrence", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(120), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("call_status", sa.String(16), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_notifications_owner_conversation", ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id", "conversation_id", "record_id", "occurrence",
            name="uq_notifications_source_occurrence",
        ),
        sa.CheckConstraint("occurrence > 0", name="ck_notifications_occurrence"),
        sa.CheckConstraint(
            "(read_at IS NULL OR published_at IS NOT NULL)"
            " AND (published_at IS NULL OR published_at >= scheduled_for)",
            name="ck_notifications_publication",
        ),
    )
    op.create_index("ix_notifications_due", "commercial_notifications", ["scheduled_for", "id"],
                    postgresql_where=sa.text("active AND published_at IS NULL"))
    op.create_index("ix_notifications_inbox", "commercial_notifications",
                    ["user_id", sa.text("published_at DESC"), sa.text("id DESC")],
                    postgresql_where=sa.text("published_at IS NOT NULL"))
    op.create_index("ix_notifications_unread", "commercial_notifications", ["user_id"],
                    postgresql_where=sa.text("published_at IS NOT NULL AND read_at IS NULL"))
    op.execute("""
        CREATE FUNCTION commercial_notify_inbox() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.published_at IS NOT NULL THEN
                    PERFORM pg_notify('bi3li_commercial_notifications', OLD.user_id::text);
                END IF;
            ELSIF NEW.published_at IS NOT NULL THEN
                PERFORM pg_notify('bi3li_commercial_notifications', NEW.user_id::text);
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER commercial_notifications_changed
        AFTER INSERT OR UPDATE OR DELETE ON commercial_notifications
        FOR EACH ROW EXECUTE FUNCTION commercial_notify_inbox();
    """)
    op.execute("""
        CREATE FUNCTION commercial_notify_assistance_episode()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND OLD.resolved_at IS NULL
              AND (NEW.resolved_at IS NOT NULL OR OLD.opened_revision <> NEW.opened_revision) THEN
                UPDATE commercial_notifications SET active = false
                WHERE user_id = OLD.user_id AND conversation_id = OLD.conversation_id
                  AND record_id = OLD.opened_revision::text AND active;
            END IF;
            IF NEW.resolved_at IS NULL
              AND (TG_OP = 'INSERT' OR OLD.opened_revision <> NEW.opened_revision) THEN
                INSERT INTO commercial_notifications (
                    user_id, conversation_id, record_id, occurrence, kind, scheduled_for, published_at
                ) VALUES (
                    NEW.user_id, NEW.conversation_id, NEW.opened_revision::text, 1, 'assistance',
                    statement_timestamp(), statement_timestamp()
                ) ON CONFLICT ON CONSTRAINT uq_notifications_source_occurrence DO NOTHING;
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER commercial_assistance_episode
        AFTER INSERT OR UPDATE OF opened_revision, resolved_at ON conversation_assistance
        FOR EACH ROW EXECUTE FUNCTION commercial_notify_assistance_episode();
    """)
    op.execute("""
        CREATE FUNCTION commercial_sync_notification_schedule()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            fresh boolean;
            was_fresh boolean;
        BEGIN
            fresh := (NEW.built_generation = NEW.generation AND NEW.format >= 3) IS TRUE;
            was_fresh := (OLD.built_generation = OLD.generation AND OLD.format >= 3) IS TRUE;
            -- Existing notices may need to display a temporary "checking" state.
            IF fresh <> was_fresh AND EXISTS (
                SELECT 1 FROM commercial_notifications n
                WHERE n.user_id = NEW.user_id AND n.conversation_id = NEW.conversation_id
                  AND n.active AND n.published_at IS NOT NULL AND n.kind <> 'assistance'
            ) THEN
                PERFORM pg_notify('bi3li_commercial_notifications', NEW.user_id::text);
            END IF;
            IF NOT fresh OR (was_fresh AND OLD.generation = NEW.generation
                AND OLD.format = NEW.format) THEN
                RETURN NULL;
            END IF;
            UPDATE commercial_notifications n SET active = false
            WHERE n.user_id = NEW.user_id AND n.conversation_id = NEW.conversation_id
              AND n.active AND n.kind <> 'assistance'
              AND NOT EXISTS (
                  SELECT 1 FROM jsonb_array_elements(NEW.payload->'actions') a
                  WHERE a->>'record_id' = n.record_id
                    AND CAST(a->'reminder'->>'occurrence' AS bigint) = n.occurrence
              );
            INSERT INTO commercial_notifications (
                user_id, conversation_id, record_id, occurrence, kind, title, scheduled_for, call_status
            )
            SELECT NEW.user_id, NEW.conversation_id, a->>'record_id',
                   CAST(a->'reminder'->>'occurrence' AS bigint), a->'reminder'->>'kind',
                   a->>'title', CAST(a->'reminder'->>'scheduled_for' AS timestamptz),
                   CASE WHEN a->>'type' = 'callback' THEN
                       CASE CAST(NEW.payload->>'callback_allowed' AS boolean)
                           WHEN true THEN 'allowed' WHEN false THEN 'refused' ELSE 'unknown' END
                   END
            FROM jsonb_array_elements(NEW.payload->'actions') a
            WHERE a->'reminder'->>'kind' IS NOT NULL
            ON CONFLICT ON CONSTRAINT uq_notifications_source_occurrence DO UPDATE
            SET active = true, title = EXCLUDED.title, kind = EXCLUDED.kind,
                call_status = EXCLUDED.call_status
            WHERE (commercial_notifications.active, commercial_notifications.title,
                   commercial_notifications.kind, commercial_notifications.call_status)
              IS DISTINCT FROM (true, EXCLUDED.title, EXCLUDED.kind, EXCLUDED.call_status);
            RETURN NULL;
        END $$;
        CREATE TRIGGER commercial_notification_schedule
        AFTER UPDATE OF generation, built_generation, format ON commercial_projections
        FOR EACH ROW EXECUTE FUNCTION commercial_sync_notification_schedule();
    """)


def downgrade():
    op.execute("DROP TRIGGER commercial_notification_schedule ON commercial_projections")
    op.execute("DROP FUNCTION commercial_sync_notification_schedule()")
    op.execute("DROP TRIGGER commercial_assistance_episode ON conversation_assistance")
    op.execute("DROP FUNCTION commercial_notify_assistance_episode()")
    op.execute("DROP TRIGGER commercial_notifications_changed ON commercial_notifications")
    op.execute("DROP FUNCTION commercial_notify_inbox()")
    op.drop_table("commercial_notifications")
