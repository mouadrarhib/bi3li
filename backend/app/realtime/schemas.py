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


class EventEnvelope[Data: BaseModel](BaseModel):
    event_id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: Data


class ConversationEvent(EventEnvelope[ConversationEventData]):
    type: Literal["conversation.created", "conversation.updated", "conversation.read"]


class MessageEvent(EventEnvelope[MessageEventData]):
    type: Literal["message.received", "message.sent", "message.status_updated"]


type RealtimeEvent = MessageEvent | ConversationEvent
