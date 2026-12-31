from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class ConversationEventData(BaseModel):
    conversation_id: UUID


class MessageEventData(ConversationEventData):
    message_id: UUID
    idempotency_key: UUID | None = None
    status: Literal["received", "pending", "sent", "delivered", "read", "failed"]


class TranscriptionEventData(ConversationEventData):
    message_id: UUID
    attachment_id: UUID
    transcription_id: UUID


class EventEnvelope[Data: BaseModel](BaseModel):
    event_id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: Data


class ConversationEvent(EventEnvelope[ConversationEventData]):
    type: Literal["conversation.created", "conversation.updated", "conversation.read"]


class MessageEvent(EventEnvelope[MessageEventData]):
    type: Literal["message.received", "message.sent", "message.status_updated"]


class TranscriptionEvent(EventEnvelope[TranscriptionEventData]):
    type: Literal["transcription.completed", "transcription.failed"]


class PreparationEvent(EventEnvelope[ConversationEventData]):
    type: Literal["reply_preparation.updated"] = "reply_preparation.updated"


class FicheEventData(ConversationEventData):
    revision: int = Field(gt=0, le=2**63 - 1)


class FicheEvent(EventEnvelope[FicheEventData]):
    type: Literal["fiche.updated"] = "fiche.updated"


class AssistanceEventData(ConversationEventData):
    revision: int = Field(gt=0, le=2**63 - 1)


class AssistanceEvent(EventEnvelope[AssistanceEventData]):
    type: Literal["assistance.updated"] = "assistance.updated"


class LabelEventData(BaseModel):
    label_id: UUID


class LabelEvent(EventEnvelope[LabelEventData]):
    type: Literal["label.created", "label.updated", "label.deleted"]


class ContactLabelsEventData(LabelEventData):
    contact_id: UUID


class ContactLabelsEvent(EventEnvelope[ContactLabelsEventData]):
    type: Literal["contact.labels_updated"] = "contact.labels_updated"


class NotificationsEventData(BaseModel):
    """Invalidate the recipient's REST snapshot without exposing notification content."""


class NotificationsEvent(EventEnvelope[NotificationsEventData]):
    type: Literal["notifications.updated"] = "notifications.updated"
    data: NotificationsEventData = Field(default_factory=NotificationsEventData)


type RealtimeEvent = (
    MessageEvent
    | ConversationEvent
    | TranscriptionEvent
    | PreparationEvent
    | FicheEvent
    | LabelEvent
    | ContactLabelsEvent
    | AssistanceEvent
    | NotificationsEvent
)
