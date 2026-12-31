import re
from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, field_validator

from app.whatsapp.gowa_config import SlotID

RawID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


def chat_identity(value: str | None) -> str | None:
    if value is None:
        return None
    pn = re.fullmatch(r"([1-9][0-9]{1,14})@s\.whatsapp\.net", value)
    if pn:
        return pn[1]
    return value if re.fullmatch(r"[1-9][0-9]{1,19}@lid", value) else None


def personal_jid(identity: str) -> str:
    return identity if identity.endswith("@lid") else f"{identity}@s.whatsapp.net"


class GoWAMediaInfo(BaseModel):
    mime_type: str | None = Field(default=None, max_length=255)
    file_name: str | None = Field(default=None, max_length=255)
    file_length: int | None = Field(default=None, gt=0)
    file_sha256: str | None = Field(
        default=None, pattern=r"^(?:[A-Za-z0-9+/]{43}=|[a-fA-F0-9]{64})$"
    )
    ptt: bool = False


class GoWAPayload(BaseModel):
    id: RawID | None = None
    ids: list[RawID] = Field(default_factory=list, max_length=256)
    chat_id: str | None = Field(default=None, max_length=255)
    chat_lid: str | None = Field(default=None, max_length=255)
    sender: str | None = Field(default=None, alias="from", max_length=255)
    from_lid: str | None = Field(default=None, max_length=255)
    sender_display_name: str | None = Field(default=None, max_length=255)
    body: str | None = Field(default=None, max_length=65536)
    is_from_me: bool | None = None
    replied_to_id: RawID | None = None
    receipt_type: str | None = Field(default=None, max_length=24)
    media_info: GoWAMediaInfo | None = None
    image: str | dict | None = None
    audio: str | dict | None = None
    video: str | dict | None = None
    document: str | dict | None = None

    @field_validator("body", "sender_display_name")
    @classmethod
    def reject_nul(cls, value: str | None) -> str | None:
        if value is not None and "\0" in value:
            raise ValueError("Invalid text.")
        return value

    @property
    def media_type(self) -> str | None:
        return next(
            (
                kind
                for kind in ("image", "audio", "video", "document")
                if getattr(self, kind) is not None
            ),
            None,
        )


class GoWAEvent(BaseModel):
    event: str = Field(pattern=r"^[a-z][a-z_.]{0,63}$")
    device_id: SlotID | None = None
    device_jid: str | None = Field(default=None, max_length=255)
    timestamp: AwareDatetime
    payload: GoWAPayload


class GoWAConnectionDetails(BaseModel):
    ready: bool


class GoWAReconcileRequest(BaseModel):
    since: AwareDatetime


class GoWAChatReconcileRequest(GoWAReconcileRequest):
    chat: str

    @field_validator("chat")
    @classmethod
    def personal_chat(cls, value: str) -> str:
        if chat_identity(value) is None:
            raise ValueError("Use a direct-chat JID.")
        return value


class GoWAReconcileResult(BaseModel):
    examined: int
    applied: int
    truncated: bool


def valid_event_time(timestamp: datetime, now: datetime) -> bool:
    return timestamp.timestamp() <= now.timestamp() + 30
