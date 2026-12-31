from collections.abc import Iterator
from functools import lru_cache
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.auth.service import reserve_auth_attempt
from app.core.config import ProtectionSettings
from app.db.session import get_db


@lru_cache
def protection_settings() -> ProtectionSettings:
    return ProtectionSettings()


@lru_cache
def expensive_slots(capacity: int) -> BoundedSemaphore:
    return BoundedSemaphore(capacity)


def limit_expensive(
    user: Annotated[UserProfile, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[ProtectionSettings, Depends(protection_settings)],
) -> Iterator[None]:
    headers = {"Cache-Control": "no-store"}
    if settings.expensive_attempts:
        try:
            retry_after = reserve_auth_attempt(
                db, "expensive", str(user.id), settings.expensive_attempts,
                settings.expensive_window_seconds,
            )
        except SQLAlchemyError:
            raise HTTPException(503, "Admission unavailable", headers=headers) from None
        if retry_after:
            headers["Retry-After"] = str(retry_after)
            raise HTTPException(429, "Too many expensive requests", headers=headers)
    slots = expensive_slots(settings.expensive_concurrency) if settings.expensive_concurrency else None
    if slots is not None and not slots.acquire(blocking=False):
        raise HTTPException(429, "Server busy", headers={**headers, "Retry-After": "2"})
    try:
        yield
    finally:
        if slots is not None:
            slots.release()
