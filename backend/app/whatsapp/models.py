from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import User
from app.db.base import Base


class WhatsAppAccount(Base):
    __tablename__ = "whatsapp_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_whatsapp_accounts_owner_id"),
        UniqueConstraint("phone_number_id", name="uq_whatsapp_accounts_phone_number_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    phone_number: Mapped[str] = mapped_column(String(32))
    phone_number_id: Mapped[str] = mapped_column(String(255))
    waba_id: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
