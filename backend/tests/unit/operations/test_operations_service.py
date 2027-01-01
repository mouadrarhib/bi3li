from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy.orm import Session

from app.operations.config import GIB, OperationsSettings
from app.operations.service import infrastructure
from app.operations.storage import DiskSpace, storage_is_critical


@pytest.mark.parametrize(("enabled", "state"), [("false", "disabled"), ("true", "warning")])
def test_queue_health_only_flags_old_ai_work_when_configured(monkeypatch, enabled, state):
    monkeypatch.setenv("DEEPSEEK_ENABLED", enabled)
    monkeypatch.setenv("ASR_AUTO_TRANSCRIBE", "false")
    db = Mock(spec=Session)
    db.execute.return_value.one.return_value = (1, datetime.now(UTC) - timedelta(hours=1))
    db.scalar.return_value = 0

    with patch("app.operations.storage.disk_usage", return_value=SimpleNamespace(free=80 * GIB, total=100 * GIB)):
        checks = {check.name: check.state for check in infrastructure(
            db, OperationsSettings(_env_file=None, queue_max_age_seconds=300)
        )}

    assert checks["Dossier work due"] == checks["Reply work due"] == state
    assert checks["Media download queue"] == "warning"


@pytest.mark.parametrize(("free", "state", "paused"), [
    (20 * GIB, "ok", False),
    (9 * GIB, "warning", False),
    (GIB // 2, "critical", True),
])
def test_storage_recommendation_warning_and_critical_pause(free, state, paused):
    settings = OperationsSettings(_env_file=None, disk_critical_free_bytes=GIB)
    space = SimpleNamespace(free=free, total=117 * GIB)
    db = Mock(spec=Session)
    db.execute.return_value.one.return_value = (0, None)
    db.scalar.return_value = 0
    with (
        patch("app.operations.storage.operations_settings", return_value=settings),
        patch("app.operations.storage.disk_usage", return_value=space),
        patch("app.operations.service.ASRAutomationSettings", return_value=SimpleNamespace(auto_transcribe=False)),
    ):
        checks = {check.name: check for check in infrastructure(db, settings)}
        assert storage_is_critical() is paused

    assert checks["API"].state == checks["PostgreSQL"].state == "ok"
    assert checks["Media filesystem"].state == state
    assert f"{free / GIB:.1f} GiB available" in checks["Media filesystem"].detail
    assert "% used" in checks["Media filesystem"].detail
    assert "25 GiB recommended" in checks["Media filesystem"].detail


def test_separate_backup_disk_does_not_pause_live_jobs():
    settings = OperationsSettings(_env_file=None)
    with (
        patch("app.operations.storage.operations_settings", return_value=settings),
        patch("app.operations.storage.filesystem_space", return_value=DiskSpace(90, 9 * GIB)),
        patch("app.operations.storage.host_filesystems", return_value={"backup": DiskSpace(99, 0)}),
    ):
        assert not storage_is_critical()
