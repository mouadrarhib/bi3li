from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "session_id"], ["user_sessions.user_id", "user_sessions.id"],
            name="fk_push_subscription_session", ondelete="CASCADE",
        ),
        UniqueConstraint("user_id", "id", name="uq_push_subscription_owner"),
        Index("ix_push_subscriptions_session", "user_id", "session_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID]
    session_id: Mapped[UUID]
    endpoint: Mapped[str] = mapped_column(String(512), unique=True)
    p256dh: Mapped[str] = mapped_column(String(87))
    auth: Mapped[str] = mapped_column(String(22))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PushDelivery(Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "subscription_id"], ["push_subscriptions.user_id", "push_subscriptions.id"],
            name="fk_push_delivery_subscription", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_push_delivery_conversation", ondelete="CASCADE",
        ),
        UniqueConstraint("subscription_id", "kind", "source_id", name="uq_push_delivery_source"),
        Index("ix_push_deliveries_pending", "created_at", "id",
              postgresql_where=text("claimed_at IS NULL")),
        Index("ix_push_deliveries_age", "created_at"),
        Index("ix_push_deliveries_conversation", "user_id", "conversation_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID]
    subscription_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    source_id: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
