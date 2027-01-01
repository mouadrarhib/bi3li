from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


class WhatsAppAccountDetails(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone_number: str
    display_name: str | None
    is_active: bool
    provider: Literal["meta", "gowa"] | None = None


class BusinessAccount(BaseModel):
    id: str = Field(pattern=r"^[0-9]+$")


class PhoneNumber(BaseModel):
    id: str = Field(pattern=r"^[0-9]+$")
    display_phone_number: str


class PagingCursors(BaseModel):
    after: str | None = None


class Paging(BaseModel):
    next: str | None = None
    cursors: PagingCursors | None = None


class PhoneNumberPage(BaseModel):
    data: list[PhoneNumber]
    paging: Paging | None = None


MetaAssetID = Annotated[str, StringConstraints(pattern=r"^[0-9]+$", max_length=255)]
SenderID = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
MessageID = Annotated[str, StringConstraints(pattern=r"^[^\x00]+$", max_length=1024)]
MessageText = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
MEDIA_TYPES = ("image", "audio", "video", "document", "sticker")
DELIVERY_STATUSES = ("sent", "delivered", "read", "failed")


def parse_webhook_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not (
        value.isascii() and value.isdecimal() and len(value) <= 12
    ):
        raise ValueError("Expected a Unix timestamp in seconds.")
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (ValueError, OverflowError, OSError):
        raise ValueError("Timestamp is out of range.") from None


class AcceptedMessage(BaseModel):
    id: MessageID


class SendTextResult(BaseModel):
    messages: list[AcceptedMessage] = Field(min_length=1, max_length=1)


class UploadedMedia(BaseModel):
    id: MetaAssetID


class ResolvedMedia(BaseModel):
    url: str
    mime_type: str
    file_size: int = Field(gt=0)
    sha256: str


class MediaLocation(ResolvedMedia):
    id: MetaAssetID


class WebhookChange(BaseModel):
    field: str
    value: dict[str, object]


class WebhookEntry(BaseModel):
    id: MetaAssetID
    changes: list[WebhookChange]


class WebhookPayload(BaseModel):
    object: Literal["whatsapp_business_account"]
    entry: list[WebhookEntry]


class WebhookPhone(BaseModel):
    phone_number_id: MetaAssetID


class ContactProfile(BaseModel):
    name: Annotated[MessageText, Field(max_length=255)] | None = None


class WebhookContact(BaseModel):
    wa_id: SenderID
    profile: ContactProfile | None = None


class ReplyContext(BaseModel):
    id: MessageID | None = None


class WebhookText(BaseModel):
    body: MessageText


class InboundMedia(BaseModel):
    id: MessageID
    mime_type: Annotated[MessageText, Field(max_length=255)] | None = None
    filename: MessageText | None = None
    caption: MessageText | None = None
    sha256: Annotated[MessageText, Field(max_length=128)] | None = None
    voice: bool | None = None
    animated: bool | None = None


class WebhookMedia(InboundMedia):
    id: MetaAssetID


class NormalizedInbound(BaseModel):
    id: MessageID
    sender: str
    timestamp: datetime
    type: str
    context: ReplyContext | None = None
    text: WebhookText | None = None
    media: InboundMedia | None = None


class WebhookMessage(BaseModel):
    id: MessageID
    sender: SenderID = Field(alias="from")
    timestamp: datetime
    type: str
    context: ReplyContext | None = None
    text: WebhookText | None = None
    image: WebhookMedia | None = None
    audio: WebhookMedia | None = None
    video: WebhookMedia | None = None
    document: WebhookMedia | None = None
    sticker: WebhookMedia | None = None

    @field_validator("timestamp", mode="before")
    @classmethod
    def parse_timestamp(cls, value: object) -> datetime:
        return parse_webhook_timestamp(value)

    @property
    def media(self) -> WebhookMedia | None:
        if self.type in MEDIA_TYPES:
            return getattr(self, self.type)
        return None

    @model_validator(mode="after")
    def require_content(self) -> "WebhookMessage":
        if self.type == "text" and self.text is None:
            raise ValueError("Missing text body.")
        if self.type in MEDIA_TYPES and self.media is None:
            raise ValueError("Missing media metadata.")
        return self


class DeliveryError(BaseModel):
    code: int


class WebhookStatus(BaseModel):
    id: MessageID
    status: str
    timestamp: datetime
    recipient_id: SenderID | None = None
    biz_opaque_callback_data: str | None = None
    errors: list[DeliveryError] = Field(default_factory=list)

    @field_validator("timestamp", mode="before")
    @classmethod
    def parse_timestamp(cls, value: object) -> datetime:
        return parse_webhook_timestamp(value)


class IncomingBatch(BaseModel):
    metadata: WebhookPhone
    contacts: list[WebhookContact] = Field(default_factory=list)
    messages: list[WebhookMessage] = Field(default_factory=list)
    statuses: list[WebhookStatus] = Field(default_factory=list)


def read_incoming_batches(body: bytes) -> list[tuple[str, IncomingBatch]]:
    payload = WebhookPayload.model_validate_json(body)
    return [
        (entry.id, IncomingBatch.model_validate(change.value))
        for entry in payload.entry
        for change in entry.changes
        if change.field == "messages"
        and (change.value.get("messages", []) != [] or change.value.get("statuses", []) != [])
    ]
