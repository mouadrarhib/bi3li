from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.conversations.models import Conversation
from app.db.base import Base

PROJECTION_FORMAT = 3
QUEUE_MIN_FORMAT = 1
REPORTING_MIN_FORMAT = 2


class CommercialProjection(Base):
    __tablename__ = "commercial_projections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"], [Conversation.user_id, Conversation.id],
            name="fk_commercial_projection_conversation", ondelete="CASCADE",
        ),
        CheckConstraint(
            "(payload IS NULL AND built_generation IS NULL AND format IS NULL)"
            " OR (payload IS NOT NULL AND built_generation IS NOT NULL AND format IS NOT NULL)",
            name="ck_commercial_projection_payload",
        ),
        CheckConstraint(
            "payload IS NULL OR (jsonb_typeof(payload->'revision') = 'number'"
            " AND jsonb_typeof(payload->'projects') = 'array'"
            " AND jsonb_typeof(payload->'actions') = 'array') IS TRUE",
            name="ck_commercial_projection_shape",
        ),
        Index(
            "ix_commercial_projection_ready", "refresh_after", "user_id", "conversation_id",
            postgresql_where=text("refresh_after IS NOT NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    generation: Mapped[UUID]
    built_generation: Mapped[UUID | None]
    format: Mapped[int | None]
    payload: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    refresh_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
