from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ErasedDelivery(Base):
    __tablename__ = "erased_deliveries"

    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    suppress_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
