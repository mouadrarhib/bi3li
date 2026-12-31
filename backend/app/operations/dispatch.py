from sqlalchemy.orm import Session

from app.operations.config import operations_settings
from app.operations.queries import active_hold


class RecoveryDispatchBlocked(Exception):
    pass


def require_dispatch_clearance(db: Session, *, lock: bool = False) -> None:
    if operations_settings().enforce_dispatch_hold:
        hold = active_hold(db, lock=lock, shared=lock)
        if hold is not None and hold.approved_at is None:
            raise RecoveryDispatchBlocked
