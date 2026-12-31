from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.customer_data.models import ErasedDelivery


def delivery_fingerprint(account_id: UUID, provider_id: str) -> str:
    return sha256(f"{account_id}:{provider_id}".encode()).hexdigest()


def erased_delivery_fingerprints(db: Session, fingerprints: list[str]) -> set[str]:
    if not fingerprints:
        return set()
    return set(db.scalars(
        select(ErasedDelivery.fingerprint).where(
            ErasedDelivery.fingerprint.in_(fingerprints),
            ErasedDelivery.suppress_until > func.now(),
        )
    ))
