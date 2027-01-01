from collections import Counter
from datetime import UTC, datetime
from logging import getLogger
from pathlib import Path
from threading import Lock
from time import monotonic

from app.operations.config import operations_settings

WEBHOOK: Counter[str] = Counter()
_lock = Lock()
_storage_failures: dict[str, datetime] = {}
logger = getLogger(__name__)


def record_webhook(outcome: str) -> None:
    with _lock:
        WEBHOOK[outcome] += 1
    if outcome == "persistence_failed":
        Heartbeat("webhook-failure").beat()
        record_storage_failure("database")


def webhook_counts() -> dict[str, int]:
    with _lock:
        return dict(WEBHOOK)


def record_storage_failure(area: str) -> None:
    now = datetime.now(UTC)
    with _lock:
        previous = _storage_failures.get(area)
        _storage_failures[area] = now
    if previous is None or (now - previous).total_seconds() > 10:
        logger.error("Storage failure: %s", area)
    Heartbeat(f"{area}-storage-failure").beat()


def storage_failure_age(area: str, directory: Path | None) -> float | None:
    now = datetime.now(UTC)
    with _lock:
        recorded = _storage_failures.get(area)
    age = heartbeat_age(directory / f"{area}-storage-failure.pulse") if directory else None
    if recorded is not None:
        elapsed = (now - recorded).total_seconds()
        return min(age, elapsed) if age is not None else elapsed
    return age


class Heartbeat:
    def __init__(self, worker: str) -> None:
        directory = operations_settings().directory
        self.path = directory / f"{worker}.pulse" if directory else None
        self.last = float("-inf")

    def beat(self) -> None:
        if self.path is not None and monotonic() - self.last >= 10:
            try:
                self.path.touch()
            except OSError:
                return
            self.last = monotonic()


def heartbeat_age(path: Path) -> float | None:
    try:
        return max(0, datetime.now(UTC).timestamp() - path.stat().st_mtime)
    except OSError:
        return None
