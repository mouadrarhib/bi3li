from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy.orm import Session

from app.operations.config import OperationsSettings
from app.operations.service import infrastructure


@pytest.mark.parametrize(("enabled", "state"), [("false", "disabled"), ("true", "warning")])
def test_queue_health_only_flags_old_ai_work_when_configured(monkeypatch, enabled, state):
    monkeypatch.setenv("DEEPSEEK_ENABLED", enabled)
    monkeypatch.setenv("ASR_AUTO_TRANSCRIBE", "false")
    db = Mock(spec=Session)
    db.execute.return_value.one.return_value = (1, datetime.now(UTC) - timedelta(hours=1))
    db.scalar.return_value = 0

    with patch("app.operations.service.disk_usage", return_value=SimpleNamespace(free=80, total=100)):
        checks = {check.name: check.state for check in infrastructure(
            db, OperationsSettings(_env_file=None, queue_max_age_seconds=300)
        )}

    assert checks["Dossier work due"] == checks["Reply work due"] == state
    assert checks["Media download queue"] == "warning"
