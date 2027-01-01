from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ENV_FILE

GIB = 1024**3


class OperationsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_OPS_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )
    directory: Path | None = None
    enforce_dispatch_hold: bool = False
    backup_max_age_hours: int = Field(default=30, gt=0)
    wal_max_age_minutes: int = Field(default=15, gt=0)
    queue_max_age_seconds: int = Field(default=300, gt=0)
    disk_min_free_percent: int = Field(default=15, ge=1, le=99)
    disk_critical_free_bytes: int = Field(default=GIB, gt=0)
    local_protection_unverified: bool = False


@lru_cache
def operations_settings() -> OperationsSettings:
    return OperationsSettings()
