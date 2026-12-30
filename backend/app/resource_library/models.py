from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VehicleModel(Base):
    __tablename__ = "vehicle_models"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    make: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(100))
    archived: Mapped[bool] = mapped_column(default=False, server_default=false())
    cover_id: Mapped[UUID | None] = mapped_column(unique=True)
    cover_mime_type: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_vehicle_models_owner_id"),
        CheckConstraint(
            "(cover_id IS NULL AND cover_mime_type IS NULL) OR "
            "(cover_id IS NOT NULL AND cover_mime_type IS NOT NULL "
            "AND cover_mime_type IN ('image/jpeg', 'image/png'))",
            name="ck_vehicle_models_cover",
        ),
        Index(
            "uq_vehicle_models_owner_name",
            user_id,
            func.lower(make),
            func.lower(model),
            unique=True,
        ),
    )


class Resource(Base):
    __tablename__ = "resources"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    vehicle_model_id: Mapped[UUID | None]
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(500))
    archived: Mapped[bool] = mapped_column(default=False, server_default=false())
    favorite: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_resources_owner_id"),
        ForeignKeyConstraint(
            ["user_id", "vehicle_model_id"],
            ["vehicle_models.user_id", "vehicle_models.id"],
            name="fk_resources_owned_vehicle_model",
        ),
        Index("ix_resources_owner_vehicle", "user_id", "vehicle_model_id"),
        Index("ix_resources_owner_created", "user_id", "created_at", "id"),
        Index("ix_resources_owner_category", user_id, func.lower(category)),
    )


class ResourceItem(Base):
    __tablename__ = "resource_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "resource_id"],
            ["resources.user_id", "resources.id"],
            name="fk_resource_items_owned_resource",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('text', 'audio', 'photo', 'video', 'document')", name="ck_resource_items_kind"
        ),
        CheckConstraint(
            "language IN ('darija', 'arabizi', 'fr')", name="ck_resource_items_language"
        ),
        CheckConstraint(
            "visibility IN ('internal', 'customer_facing')", name="ck_resource_items_visibility"
        ),
        CheckConstraint("position >= 0", name="ck_resource_items_position"),
        CheckConstraint(
            "(kind = 'text' AND text IS NOT NULL AND mime_type IS NULL AND filename IS NULL "
            "AND size_bytes IS NULL) OR "
            "(kind <> 'text' AND text IS NULL AND mime_type IS NOT NULL AND filename IS NOT NULL "
            "AND size_bytes IS NOT NULL AND size_bytes > 0)",
            name="ck_resource_items_payload",
        ),
        Index("ix_resource_items_order", "user_id", "resource_id", "position", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    resource_id: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str | None] = mapped_column(String(200))
    language: Mapped[str | None] = mapped_column(String(16))
    visibility: Mapped[str] = mapped_column(String(16))
    automatic_use: Mapped[str | None] = mapped_column(String(24))
    position: Mapped[int]
    text: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(String(64))
    filename: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationResourceVehicle(Base):
    __tablename__ = "conversation_resource_vehicles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_resource_vehicle_conversation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "vehicle_model_id"],
            ["vehicle_models.user_id", "vehicle_models.id"],
            name="fk_resource_vehicle_model",
            ondelete="CASCADE",
        ),
        Index("ix_resource_vehicle_owner_model", "user_id", "vehicle_model_id"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    vehicle_model_id: Mapped[UUID]


class MessageResourceItem(Base):
    __tablename__ = "message_resource_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id", "message_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
            name="fk_message_resource_item_message",
            ondelete="CASCADE",
        ),
        Index("ix_message_resource_items_owner_item", "user_id", "resource_item_id"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(primary_key=True)
    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    # Keep the source ID when the library item is removed.
    resource_item_id: Mapped[UUID] = mapped_column(primary_key=True)
