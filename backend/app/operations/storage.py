from dataclasses import dataclass
from errno import EDQUOT, EIO, ENOSPC, EROFS
from json import loads
from pathlib import Path
from shutil import disk_usage

from app.core.config import MediaSettings
from app.operations.config import GIB, OperationsSettings, operations_settings
from app.operations.telemetry import heartbeat_age

RECOMMENDED_FREE_BYTES = 25 * GIB
DISK_FAILURE_ERRNOS = frozenset((EDQUOT, EIO, ENOSPC, EROFS))


@dataclass(frozen=True)
class DiskSpace:
    used_percent: float
    available_bytes: int | None

    def is_critical(self, settings: OperationsSettings) -> bool:
        return self.available_bytes is not None and self.available_bytes < settings.disk_critical_free_bytes


def filesystem_space(root: Path) -> DiskSpace | None:
    try:
        space = disk_usage(root if root.exists() else root.parent)
        if space.total > 0:
            return DiskSpace(100 * (space.total - space.free) / space.total, space.free)
    except OSError:
        pass
    return None


def host_filesystems(settings: OperationsSettings) -> dict[str, DiskSpace]:
    if settings.directory is None:
        return {}
    probe = settings.directory / "storage-probe.json"
    age = heartbeat_age(probe)
    if age is None or age > 900:
        return {}
    try:
        values = loads(probe.read_text())
    except (ValueError, OSError):
        return {}
    if not isinstance(values, dict):
        return {}
    result = {}
    for key in ("db", "backup"):
        used = values.get(key)
        available = values.get(f"{key}_available")
        if type(used) is int and 0 <= used <= 100:
            result[key] = DiskSpace(used, available if type(available) is int and available >= 0 else None)
    return result


def storage_is_critical(*, media_root: Path | None = None) -> bool:
    settings = operations_settings()
    if media_root is None:
        media_root = MediaSettings().directory
    disks = (filesystem_space(media_root), host_filesystems(settings).get("db"))
    return any(disk is not None and disk.is_critical(settings) for disk in disks)
