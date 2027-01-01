from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

type State = Literal["ok", "warning", "critical", "unavailable", "disabled"]
type Disposition = Literal["provider_checked", "unresolved_do_not_resend"]


class Check(BaseModel):
    name: str
    state: State
    detail: str


class SendRow(BaseModel):
    message_id: UUID
    conversation_id: UUID
    created_at: datetime
    status: Literal["pending", "sent"]
    disposition: Disposition | None


class Status(BaseModel):
    checks: list[Check]
    recovery_hold: bool
    unknown_unreviewed: int
    sends: list[SendRow]
    has_more_sends: bool


class RecordReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disposition: Disposition


class ApproveRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: Literal["RECONCILED"]
