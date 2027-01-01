from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import User
from app.db.base import Base


class WhatsAppAccount(Base):
    __tablename__ = "whatsapp_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_whatsapp_accounts_owner_id"),
        UniqueConstraint("phone_number_id", name="uq_whatsapp_accounts_phone_number_id"),
        CheckConstraint(
            "(provider = 'meta' AND gowa_jid IS NULL) OR "
            "(provider = 'gowa' AND gowa_jid IS NOT NULL)",
            name="ck_whatsapp_accounts_provider_binding",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    phone_number: Mapped[str] = mapped_column(String(32))
    phone_number_id: Mapped[str] = mapped_column(String(255))
    waba_id: Mapped[str] = mapped_column(String(255))
    provider: Mapped[str] = mapped_column(String(8), server_default="meta")
    gowa_jid: Mapped[str | None] = mapped_column(String(255), unique=True)
    gowa_pairing_session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_sessions.id", name="fk_whatsapp_accounts_gowa_pairing_session", ondelete="SET NULL"
        )
    )
    gowa_pairing_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    display_name: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GoWAAlias(Base):
    __tablename__ = "gowa_contact_aliases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "account_id"], ["whatsapp_accounts.user_id", "whatsapp_accounts.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "contact_id"], ["contacts.user_id", "contacts.id"], ondelete="CASCADE",
        ),
    )

    account_id: Mapped[UUID] = mapped_column(primary_key=True)
    identity: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[UUID]
    contact_id: Mapped[UUID]


class GoWADelivery(Base):
    __tablename__ = "gowa_webhook_deliveries"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("whatsapp_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    body_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GoWAPendingReceipt(Base):
    __tablename__ = "gowa_pending_receipts"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("whatsapp_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    provider_id: Mapped[str] = mapped_column(String(69), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
