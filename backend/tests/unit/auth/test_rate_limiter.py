from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.auth.service import reserve_auth_attempt


def test_rate_limiter_reclaims_expired_windows_without_evicting_live_clients() -> None:
    db = MagicMock(spec=Session)
    db.scalar.return_value = 1

    retry_after = reserve_auth_attempt(db, "login", "192.0.2.1", 2, 60)

    assert retry_after == 0
    claim = str(db.scalar.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (scope, client_ip) DO UPDATE" in claim
    assert "auth_rate_limits.attempts <" in claim and "CASE WHEN" in claim
    cleanup = str(db.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "auth_rate_limits.expires_at <= statement_timestamp()" in cleanup
    assert "FOR UPDATE SKIP LOCKED" in cleanup and "LIMIT" in cleanup
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize(("remaining", "expected"), [(Decimal("2.1"), 3), (None, 1)])
def test_rate_limiter_denies_without_incrementing_or_pruning(
    remaining: Decimal | None, expected: int
) -> None:
    db = MagicMock(spec=Session)
    db.scalar.side_effect = [None, remaining]

    retry_after = reserve_auth_attempt(db, "recovery", "192.0.2.1", 2, 60)

    assert retry_after == expected
    lookup = db.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    assert set(lookup.params.values()) == {"recovery", "192.0.2.1"}
    db.execute.assert_not_called()
