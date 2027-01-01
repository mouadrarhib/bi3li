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

from app.auth.schemas import NormalizedEmail
from app.core.config import ENV_FILE, normalize_international_number

SlotID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
PhoneJID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{1,14}@s\.whatsapp\.net$")]
PRIVATE_MANAGEMENT_ORIGIN = "http://bi3li-gowa.internal:3000"


class GoWADeviceSettings(BaseModel):
    api_key: SecretStr
    webhook_secret: SecretStr
    manage_session: bool = False
    pairing_owner: NormalizedEmail | None = None
    pairing_number: str | None = None
    authorized_recipient: str | None = None
    auto_send_test_recipient: str | None = None
    production_auto_send: bool = False
    production_send_api_key: SecretStr | None = None
    commercial_manual_replies: bool = False
    use_device_key_for_commercial_replies: bool = False

    @field_validator("api_key", "webhook_secret", "production_send_api_key")
    @classmethod
    def strong_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        secret = value.get_secret_value()
        if len(secret) < 32 or not secret.isascii() or any(not 33 <= ord(c) <= 126 for c in secret):
            raise ValueError("Use a generated non-whitespace secret of at least 32 characters.")
        return value

    @field_validator("authorized_recipient", "auto_send_test_recipient", "pairing_number")
    @classmethod
    def normalize_recipient(cls, value: str | None) -> str | None:
        return normalize_international_number(value) if value is not None else None

    @model_validator(mode="after")
    def validate_pairing_assignment(self) -> "GoWADeviceSettings":
        if (self.pairing_owner is None) != (self.pairing_number is None) or (
            self.pairing_owner is not None and not self.manage_session
        ):
            raise ValueError("Pairing requires a designated owner, number and managed session.")
        if self.use_device_key_for_commercial_replies and (
            self.manage_session or self.production_send_api_key is not None
        ):
            raise ValueError("A shared device sending key must not be used for session management.")
        return self

    @property
    def automatic_recipient(self) -> str | None:
        if self.authorized_recipient == self.auto_send_test_recipient:
            return self.auto_send_test_recipient
        return None

    def production_credentials(self) -> "GoWADeviceSettings | None":
        return self.commercial_credentials() if self.production_auto_send else None

    def commercial_credentials(self) -> "GoWADeviceSettings | None":
        if self.use_device_key_for_commercial_replies:
            return self
        if self.production_send_api_key is None:
            return None
        return self.model_copy(update={"api_key": self.production_send_api_key})


class GoWASettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GOWA_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    enabled: bool = False
    management_enabled: bool = False
    private_management_http: bool = False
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
        ):
            raise ValueError("Use a GoWA origin without credentials or a path.")
        return str(url).rstrip("/")

    @model_validator(mode="after")
    def separate_credentials(self) -> "GoWASettings":
        base = httpx.URL(self.base_url)
        if (
            base.scheme == "http"
            and base.host not in ("127.0.0.1", "::1", "localhost")
            and not (
                self.base_url == PRIVATE_MANAGEMENT_ORIGIN
                and self.private_management_http
                and self.management_enabled
                and not (self.enabled or self.outbound_enabled or self.automatic_enabled)
            )
        ):
            raise ValueError("Non-loopback HTTP is restricted to private management only.")
        keys = [
            value.get_secret_value()
            for device in self.devices.values()
            for value in (device.webhook_secret, device.api_key, device.production_send_api_key)
            if value is not None
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Use separate credentials for every device and capability.")
        assignments = [device for device in self.devices.values() if device.pairing_owner]
        if len({device.pairing_owner for device in assignments}) != len(assignments) or len(
            {device.pairing_number for device in assignments}
        ) != len(assignments):
            raise ValueError("Pairing assignments must have distinct owners and numbers.")
        return self
