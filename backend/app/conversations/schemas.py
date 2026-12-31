from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, field_validator

from app.assistance.schemas import AssistanceDetails
from app.labels.schemas import LabelDetails, LabelID
from app.transcription.schemas import AttachmentTranscription
from app.whatsapp.schemas import WhatsAppAccountDetails

OutgoingStatus = Literal["pending", "sent", "delivered", "read", "failed"]


class SendTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    content: str = Field(min_length=1, max_length=4096, repr=False)
    resource_item_ids: tuple[UUID, ...] = Field(default=(), max_length=10)
    expected_read_version: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Use nonblank text without null characters.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Text must be valid UTF-8.") from None
        return value


class SendResourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: UUID
    expected_read_version: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)


class OutgoingMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    whatsapp_message_id: str | None
    idempotency_key: UUID | None = None
    status: OutgoingStatus
    message_timestamp: datetime


class HistoryPagination(BaseModel):
    limit: int = Field(default=30, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=512)


class ConversationFilters(HistoryPagination):
    account_id: UUID | None = None
    label_id: LabelID | None = None
    unread: bool | None = None
    search: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$"
            ),
        ]
        | None
    ) = None


class HistoryPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None
    has_more: bool


class ContactDetails(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    whatsapp_id: str
    phone_number: str
    profile_name: str | None


class MessagePreview(BaseModel):
    id: UUID
    direction: Literal["inbound", "outbound"]
    message_type: str
    preview: str | None
    message_timestamp: datetime


class ConversationDetails(BaseModel):
    id: UUID
    status: str
    unread_count: int
    read_version: int
    last_message_at: datetime | None
    contact: ContactDetails
    whatsapp_account: WhatsAppAccountDetails
    last_message: MessagePreview | None
    labels: list[LabelDetails]
    assistance: AssistanceDetails | None = None


class AttachmentMetadata(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    media_id: str | None
    media_type: str
    mime_type: str | None
    filename: str | None
    file_size: int | None
    availability: Literal["pending", "available", "unavailable"] = "unavailable"
    transcription: AttachmentTranscription | None = None


class HistoryMessage(BaseModel):
    id: UUID
    whatsapp_message_id: str | None
    idempotency_key: UUID | None = None
    direction: Literal["inbound", "outbound"]
    message_type: str
    content: str | None
    status: str
    message_timestamp: datetime
    reply_to_id: UUID | None
    reply_to: MessagePreview | None
    attachments: list[AttachmentMetadata]


class MarkReadRequest(BaseModel):
    read_version: StrictInt = Field(ge=0, le=2**63 - 1)
