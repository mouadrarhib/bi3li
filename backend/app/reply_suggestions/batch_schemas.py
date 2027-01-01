from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class PreviewRequest(BaseModel):
    mode: Literal["draft", "send"]
    cursor: str | None = Field(default=None, max_length=512)


class ApprovalRequest(BaseModel):
    mode: Literal["draft", "send"]
    authorized: Literal[True]

    @field_validator("authorized", mode="before")
    @classmethod
    def require_explicit_true(cls, value: object) -> Literal[True]:
        if value is not True:
            raise ValueError("Explicit approval is required.")
        return True


class BatchConversation(BaseModel):
    conversation_id: UUID
    name: str
    provider: str
    status: str
    reason: str | None


class BatchView(BaseModel):
    id: UUID
    mode: str
    status: str
    estimated_cost: int
    truncated: bool
    next_cursor: str | None = None
    reason: str | None
    conversations: list[BatchConversation]
