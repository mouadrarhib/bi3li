import re
from base64 import urlsafe_b64decode
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import BaseModel, ConfigDict, Field, field_validator

PushKind = Literal["incoming_message", "assistance", "callback_due", "overdue_action"]
_PUSH_ENDPOINT = re.compile(
    r"https://(?:fcm\.googleapis\.com/(?:fcm/send|wp)/"
    r"|updates\.push\.services\.mozilla\.com/wpush/v2/"
    r"|web\.push\.apple\.com/)[A-Za-z0-9_:+/=-]+"
)


def valid_endpoint(value: str) -> bool:
    return len(value) <= 512 and _PUSH_ENDPOINT.fullmatch(value) is not None


class DeviceLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str | None = Field(default=None, max_length=512)


class DeviceEndpoint(DeviceLookup):
    endpoint: str = Field(max_length=512)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        if not valid_endpoint(value):
            raise ValueError("Unsupported push service")
        return value


class DeviceMutation(DeviceEndpoint):
    session_id: UUID


class DeviceSubscription(DeviceMutation):
    p256dh: str = Field(pattern=r"^[A-Za-z0-9_-]{87}$")
    auth: str = Field(pattern=r"^[A-Za-z0-9_-]{22}$")
    expiration_time: int | None = Field(default=None, ge=0, le=253402300799000)

    @field_validator("p256dh")
    @classmethod
    def validate_public_key(cls, value: str) -> str:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), urlsafe_b64decode(value + "="))
        return value

    @property
    def expires_at(self) -> datetime | None:
        if self.expiration_time is not None:
            return datetime.fromtimestamp(self.expiration_time / 1000, UTC)
        return None


class DeviceStatus(BaseModel):
    enabled: bool
    public_key: str | None
    user_id: UUID
    session_id: UUID


class PushLookup(DeviceEndpoint):
    id: UUID


class PushTarget(BaseModel):
    kind: PushKind
    conversation_id: UUID
    record_id: str | None = None
