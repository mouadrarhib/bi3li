import re
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BI3LI_", env_file=ENV_FILE, extra="ignore")

    app_name: str = "Bi3Li"


class PushSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_PUSH_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    vapid_private_key: SecretStr | None = None
    vapid_subject: str = ""


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_AUTH_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "production"] = "development"
    challenge_ttl_seconds: int = Field(default=300, gt=0)
    cookie_secure: bool = True
    login_rate_limit_attempts: int = Field(default=5, gt=0)
    login_rate_limit_window_seconds: int = Field(default=60, gt=0)
    mfa_rate_limit_attempts: int = Field(default=0, ge=0)
    mfa_encryption_key: SecretStr | None = None
    session_idle_timeout_seconds: int = Field(default=1800, gt=0)
    session_absolute_timeout_seconds: int = Field(default=43200, gt=0)
    recent_mfa_seconds: int = Field(default=300, gt=0)
    csrf_trusted_origins: list[str] | None = None

    @property
    def secure_cookies(self) -> bool:
        return self.environment == "production" or self.cookie_secure

    @property
    def allowed_csrf_origins(self) -> list[str]:
        if self.csrf_trusted_origins is not None:
            return self.csrf_trusted_origins
        if self.environment == "production":
            return []
        return [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8002",
            "http://127.0.0.1:8002",
        ]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_DB_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    host: str = "localhost"
    port: int = 5432
    name: str = "bi3li_db"
    user: str
    password: SecretStr

    @property
    def url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.name,
        )


class MediaSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_MEDIA_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    root: Path = Path(".media")
    ffmpeg: str = Field(default="ffmpeg", min_length=1, pattern=r"^[^\x00]+$")
    ffprobe: str = Field(default="ffprobe", min_length=1, pattern=r"^[^\x00]+$")
    max_upload_bytes: int = Field(default=100_000_000, ge=1024, le=100_000_000)
    max_storage_bytes: int = Field(default=0, ge=0)
    quarantine_invalid: bool = False
    allow_customer_documents: bool = True

    @property
    def directory(self) -> Path:
        return ENV_FILE.parent / self.root


class ASRSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ASR_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8090")
    connect_timeout_seconds: float = Field(default=3, gt=0, allow_inf_nan=False)
    read_timeout_seconds: float = Field(default=120, gt=0, allow_inf_nan=False)
    conversion_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)
    max_audio_seconds: int = Field(default=301, ge=1, le=301)
    concurrency: int = Field(default=0, ge=0, le=16)

    @property
    def request_timeout_seconds(self) -> float:
        # Bound the entire request as well as HTTPX's per-operation timeouts.
        return self.connect_timeout_seconds + 2 * self.read_timeout_seconds

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if any(
            part is not None
            for part in (value.username, value.password, value.query, value.fragment)
        ):
            raise ValueError("Use an ASR base URL without credentials, a query, or a fragment.")
        return value


class ASRAutomationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ASR_", env_file=ENV_FILE, extra="ignore")

    auto_transcribe: bool = False


class ProtectionSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_PROTECTION_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    expensive_attempts: int = Field(default=0, ge=0)
    expensive_window_seconds: int = Field(default=60, gt=0)
    expensive_concurrency: int = Field(default=0, ge=0)
    websocket_per_owner: int = Field(default=8, gt=0)
    websocket_total: int = Field(default=128, gt=0)


class DeepSeekSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEEPSEEK_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    enabled: bool = False
    extraction_version: int = Field(default=3, ge=2, le=3)
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$")
    api_key: SecretStr
    evaluation_owner_id: UUID | None = None

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[\x21-\x7e]+", value.get_secret_value()):
            raise ValueError("Use a nonblank ASCII bearer token.")
        return value


class ReplyGuidanceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_REPLY_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    sales_playbook_path: Path | None = None
    darija_examples_path: Path | None = None


def normalize_international_number(value: str) -> str:
    number = re.sub(r"[ ().-]", "", value).removeprefix("+")
    if not re.fullmatch(r"[1-9][0-9]{1,14}", number):
        raise ValueError("Use an international number with its country code.")
    return number


class WhatsAppWebhookSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="META_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    app_secret: SecretStr
    verify_token: SecretStr

    @field_validator("app_secret", "verify_token")
    @classmethod
    def validate_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("A nonblank value is required.")
        return value


class WhatsAppSettings(WhatsAppWebhookSettings):
    access_token: SecretStr
    outbound_enabled: bool = True
    waba_id: str = Field(pattern=r"^[0-9]+$", max_length=255)
    phone_number_id: str = Field(pattern=r"^[0-9]+$", max_length=255)
    display_number: str
    authorized_recipient: str
    auto_send_test_recipient: str | None = None
    api_version: str = Field(pattern=r"^v[0-9]+\.[0-9]+$")

    @field_validator("access_token")
    @classmethod
    def validate_bearer_token(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[\x21-\x7e]+", value.get_secret_value()):
            raise ValueError("Use a token without whitespace or non-ASCII characters.")
        return value

    @field_validator("display_number", "authorized_recipient")
    @classmethod
    def validate_number(cls, value: str) -> str:
        return normalize_international_number(value)

    @field_validator("auto_send_test_recipient", mode="before")
    @classmethod
    def validate_test_number(cls, value: str | None) -> str | None:
        try:
            return normalize_international_number(value) if value else None
        except ValueError:
            return None

    @property
    def automatic_recipient(self) -> str | None:
        if self.auto_send_test_recipient == self.authorized_recipient:
            return self.auto_send_test_recipient
        return None
