from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import User
from app.contacts.models import Contact
from app.db.base import Base


class CustomerLabel(Base):
    __tablename__ = "customer_labels"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_customer_labels_owner_id"),
        UniqueConstraint("user_id", "normalized_name", name="uq_customer_labels_owner_name"),
        CheckConstraint(
            "normalized_name <> 'assistance humaine'", name="ck_customer_labels_reserved_name"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    name: Mapped[str] = mapped_column(String(80))
    normalized_name: Mapped[str] = mapped_column(String(240, collation="C"))
    color: Mapped[str] = mapped_column(String(16))


class ContactLabel(Base):
    __tablename__ = "contact_labels"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "contact_id"],
            [Contact.user_id, Contact.id],
            name="fk_contact_labels_owner_contact",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "label_id"],
            [CustomerLabel.user_id, CustomerLabel.id],
            name="fk_contact_labels_owner_label",
            ondelete="CASCADE",
        ),
        Index("ix_contact_labels_owner_label_contact", "user_id", "label_id", "contact_id"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    contact_id: Mapped[UUID] = mapped_column(primary_key=True)
    label_id: Mapped[UUID] = mapped_column(primary_key=True)
