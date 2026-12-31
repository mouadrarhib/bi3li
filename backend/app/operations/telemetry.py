from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic

from app.operations.config import operations_settings

WEBHOOK: Counter[str] = Counter()
_lock = Lock()


def record_webhook(outcome: str) -> None:
    with _lock:
        WEBHOOK[outcome] += 1
    if outcome == "persistence_failed":
        Heartbeat("webhook-failure").beat()


def webhook_counts() -> dict[str, int]:
    with _lock:
        return dict(WEBHOOK)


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
