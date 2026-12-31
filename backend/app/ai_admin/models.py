from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AIPolicy(Base):
    __tablename__ = "ai_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_ai_policy_singleton"),
        CheckConstraint("daily_limit >= 0 AND monthly_limit >= 0", name="ck_ai_policy_limits"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    daily_limit: Mapped[int | None] = mapped_column(BigInteger)
    monthly_limit: Mapped[int | None] = mapped_column(BigInteger)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIAccountPolicy(Base):
    __tablename__ = "ai_account_policy"
    __table_args__ = (
        CheckConstraint("daily_limit >= 0 AND monthly_limit >= 0", name="ck_ai_account_limits"),
    )

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    paused: Mapped[bool] = mapped_column(server_default=text("false"))
    daily_limit: Mapped[int | None] = mapped_column(BigInteger)
    monthly_limit: Mapped[int | None] = mapped_column(BigInteger)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIPrice(Base):
    __tablename__ = "ai_prices"
    __table_args__ = (
        CheckConstraint(
            "cached_input >= 0 AND uncached_input > 0 AND output > 0 AND cached_input <= uncached_input",
            name="ck_ai_price_rates",
        ),
        Index("ix_ai_prices_model_version", "model", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model: Mapped[str] = mapped_column(String(128))
    cached_input: Mapped[int] = mapped_column(BigInteger)
    uncached_input: Mapped[int] = mapped_column(BigInteger)
    output: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIAttempt(Base):
    __tablename__ = "ai_attempts"
    __table_args__ = (
        CheckConstraint("reserved >= 0 AND booked >= 0 AND estimated_cost >= 0", name="ck_ai_attempt_costs"),
        Index("ix_ai_attempts_started", "started_at"),
        Index("ix_ai_attempts_owner_started", "owner_id", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    feature: Mapped[str] = mapped_column(String(32))
    caller: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(128))
    price_id: Mapped[int | None] = mapped_column(ForeignKey("ai_prices.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(32))
    reserved: Mapped[int] = mapped_column(BigInteger, default=0)
    booked: Mapped[int] = mapped_column(BigInteger, default=0)
    estimated_cost: Mapped[int | None] = mapped_column(BigInteger)
    prompt_tokens: Mapped[int | None] = mapped_column(BigInteger)
    completion_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cache_hit_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cache_miss_tokens: Mapped[int | None] = mapped_column(BigInteger)
    reasoning_tokens: Mapped[int | None] = mapped_column(BigInteger)
    latency_ms: Mapped[int | None]
    http_status: Mapped[int | None]
