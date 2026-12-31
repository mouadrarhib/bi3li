from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from sqlalchemy import delete

from app.conversations.service import _dispatch
from app.operations.config import OperationsSettings
from app.operations.dispatch import RecoveryDispatchBlocked
from app.operations.models import RecoveryHold


def test_recovery_hold_blocks_actual_provider_boundary_even_when_enabled(sessions):
    settings = OperationsSettings(enforce_dispatch_hold=True)
    now = datetime.now(UTC)
    with sessions.begin() as db:
        db.add(RecoveryHold(id=1, started_at=now))
    try:
        with (
            patch("app.operations.dispatch.operations_settings", return_value=settings),
            patch("app.conversations.service.operations_settings", return_value=settings),
            sessions() as db,
        ):
            delivered = []
            with pytest.raises(RecoveryDispatchBlocked), _dispatch(db, None):
                delivered.append("provider invoked")
            assert delivered == []

            with db.begin():
                db.get(RecoveryHold, 1).approved_at = now
            with _dispatch(db, None):
                delivered.append("provider invoked")
            assert delivered == ["provider invoked"]
    finally:
        with sessions.begin() as db:
            db.execute(delete(RecoveryHold).where(RecoveryHold.id == 1))
