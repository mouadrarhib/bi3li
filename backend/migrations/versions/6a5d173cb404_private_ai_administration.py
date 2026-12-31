"""Add private AI policies, price versions and attempt accounting."""

import sqlalchemy as sa
from alembic import op

revision = "6a5d173cb404"
down_revision = "d74cbca14621"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_policy",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("daily_limit", sa.BigInteger),
        sa.Column("monthly_limit", sa.BigInteger),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_ai_policy_singleton"),
        sa.CheckConstraint("daily_limit >= 0 AND monthly_limit >= 0", name="ck_ai_policy_limits"),
    )
    op.execute("INSERT INTO ai_policy (id) VALUES (1)")
    op.create_table(
        "ai_account_policy",
        sa.Column("owner_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("paused", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("daily_limit", sa.BigInteger),
        sa.Column("monthly_limit", sa.BigInteger),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("daily_limit >= 0 AND monthly_limit >= 0", name="ck_ai_account_limits"),
    )
    op.create_table(
        "ai_prices",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("cached_input", sa.BigInteger, nullable=False),
        sa.Column("uncached_input", sa.BigInteger, nullable=False),
        sa.Column("output", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "cached_input >= 0 AND uncached_input > 0 AND output > 0 AND cached_input <= uncached_input",
            name="ck_ai_price_rates",
        ),
    )
    op.create_index("ix_ai_prices_model_version", "ai_prices", ["model", "id"])
    op.create_table(
        "ai_attempts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("owner_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("feature", sa.String(32), nullable=False),
        sa.Column("caller", sa.String(16), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("price_id", sa.BigInteger, sa.ForeignKey("ai_prices.id")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("reserved", sa.BigInteger, nullable=False),
        sa.Column("booked", sa.BigInteger, nullable=False),
        sa.Column("estimated_cost", sa.BigInteger),
        sa.Column("prompt_tokens", sa.BigInteger),
        sa.Column("completion_tokens", sa.BigInteger),
        sa.Column("cache_hit_tokens", sa.BigInteger),
        sa.Column("cache_miss_tokens", sa.BigInteger),
        sa.Column("reasoning_tokens", sa.BigInteger),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("http_status", sa.Integer),
        sa.CheckConstraint("reserved >= 0 AND booked >= 0 AND estimated_cost >= 0", name="ck_ai_attempt_costs"),
    )
    op.create_index("ix_ai_attempts_started", "ai_attempts", ["started_at"])
    op.create_index("ix_ai_attempts_owner_started", "ai_attempts", ["owner_id", "started_at"])
    for table in ("customer_intelligence_jobs", "reply_preparations"):
        # Old backlog is never eligible for a newly enabled billing policy.
        op.add_column(table, sa.Column(
            "queued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("'epoch'"),
        ))
        op.alter_column(table, "queued_at", server_default=sa.text("clock_timestamp()"))


def downgrade() -> None:
    op.drop_column("reply_preparations", "queued_at")
    op.drop_column("customer_intelligence_jobs", "queued_at")
    op.drop_table("ai_attempts")
    op.drop_table("ai_prices")
    op.drop_table("ai_account_policy")
    op.drop_table("ai_policy")
