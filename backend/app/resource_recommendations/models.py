from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

Outcome = Literal["accepted", "dismissed", "replaced"]


class RecommendationReview(Base):
    __tablename__ = "resource_recommendation_reviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_recommendation_review_source",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "outcome IN ('accepted', 'dismissed', 'replaced')",
            name="ck_recommendation_review_outcome",
        ),
        CheckConstraint(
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
        Index("ix_recommendation_reviews_owner_created", "user_id", "created_at"),
        Index("ix_recommendation_reviews_source", "user_id", "conversation_id", "message_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    message_id: Mapped[UUID]
    # Keep resource IDs for reporting after a library resource is deleted.
    suggested_resource_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    selected_resource_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), default=list)
    outcome: Mapped[Outcome | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
