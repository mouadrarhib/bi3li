from typing import Annotated

import httpx
from pydantic import (
    BaseModel,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ENV_FILE, normalize_international_number

SlotID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
PhoneJID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{1,14}@s\.whatsapp\.net$")]


class GoWADeviceSettings(BaseModel):
    api_key: SecretStr
    webhook_secret: SecretStr
    manage_session: bool = False
    authorized_recipient: str | None = None
    auto_send_test_recipient: str | None = None

    @field_validator("api_key", "webhook_secret")
    @classmethod
    def strong_secret(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if len(secret) < 32 or not secret.isascii() or any(not 33 <= ord(c) <= 126 for c in secret):
            raise ValueError("Use a generated non-whitespace secret of at least 32 characters.")
        return value

    @field_validator("authorized_recipient", "auto_send_test_recipient")
    @classmethod
    def normalize_recipient(cls, value: str | None) -> str | None:
        return normalize_international_number(value) if value is not None else None

    @property
    def automatic_recipient(self) -> str | None:
        if self.authorized_recipient == self.auto_send_test_recipient:
            return self.auto_send_test_recipient
        return None


class GoWASettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GOWA_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    enabled: bool = False
    management_enabled: bool = False
    outbound_enabled: bool = False
    automatic_enabled: bool = False
    base_url: str = "http://127.0.0.1:30126"
    devices: dict[SlotID, GoWADeviceSettings] = Field(default_factory=dict, max_length=32)

    @field_validator("base_url")
    @classmethod
    def trusted_origin(cls, value: str) -> str:
        url = httpx.URL(value)
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or url.userinfo
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or (url.scheme == "http" and url.host not in ("127.0.0.1", "::1", "localhost"))
        ):
            raise ValueError("Use an HTTPS origin or an HTTP loopback origin.")
        return str(url).rstrip("/")

    @model_validator(mode="after")
    def separate_credentials(self) -> "GoWASettings":
        keys = [
            value.get_secret_value()
            for device in self.devices.values()
            for value in (device.webhook_secret, device.api_key)
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Use separate credentials for every device and capability.")
        return self
