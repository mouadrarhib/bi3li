from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

from app.reply_suggestions.models import JobStatus

MAX_SUPPORTING_RESOURCES = 5
MAX_APPROVED_CHARS = 800
MAX_DRAFT_CHARS = 360
ResourceID = Annotated[UUID, Field(strict=False)]


def _plain_text(value: str) -> str:
    if "\0" in value:
        raise ValueError("Text cannot contain null characters.")
    value.encode("utf-8")
    return value


Draft = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_DRAFT_CHARS),
    AfterValidator(_plain_text),
]


class SuggestedReply(BaseModel):
    suggested_reply: str | None
    supporting_resource_ids: list[UUID]
    human_assistance_required: bool


class PreparationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class PreparedReply(BaseModel):
    status: JobStatus = "idle"
    generation: str | None = None
    read_version: int | None = None
    message_id: UUID | None = None
    suggestion: SuggestedReply | None = None


class ReplyProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal[
        "greeting",
        "qualification",
        "follow_up",
        "clarification",
        "approved_text",
        "handoff",
        "no_reply",
    ]
    language: Literal["darija", "arabizi", "fr"]
    draft: Draft | None
    approved_text_id: ResourceID | None
    supporting_resource_ids: list[ResourceID] = Field(max_length=MAX_SUPPORTING_RESOURCES)

    @model_validator(mode="after")
    def require_one_reply_source(self) -> "ReplyProposal":
        if self.kind in {"handoff", "no_reply"}:
            valid = (
                self.draft is None
                and self.approved_text_id is None
                and not self.supporting_resource_ids
            )
        elif self.kind == "approved_text":
            valid = self.draft is None and self.approved_text_id is not None
        else:
            valid = self.draft is not None and self.approved_text_id is None
        if not valid:
            raise ValueError("Reply source does not match the requested reply kind.")
        return self
