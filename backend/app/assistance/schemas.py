from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class AssistanceReason(StrEnum):
    SALESPERSON_REVIEW = "salesperson_review"
    CALLBACK_REQUESTED = "callback_requested"
    QUOTATION_REQUESTED = "quotation_requested"
    PRICING_OR_NEGOTIATION = "pricing_or_negotiation"
    FINANCING_REQUESTED = "financing_requested"
    RESOURCE_UNAVAILABLE = "resource_unavailable"


type AssistanceSignal = tuple[UUID, AssistanceReason]


class AssistanceTriggerDetails(BaseModel):
    message_id: UUID
    reason: AssistanceReason
    revision: int
    created_at: datetime


class AssistanceDetails(BaseModel):
    status: Literal["active", "resolved"]
    revision: int
    opened_at: datetime
    resolved_at: datetime | None
    resolved_by: UUID | None
    triggers: list[AssistanceTriggerDetails]


class ResolveAssistanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(gt=0, le=2**63 - 1)
