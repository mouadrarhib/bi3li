from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    StringConstraints,
    model_validator,
)

from app.assistance.schemas import AssistanceSignal
from app.reply_suggestions.models import JobStatus
from app.resource_library.schemas import CatalogResource, CatalogVehicle, ItemView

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


@dataclass(frozen=True)
class CatalogSend:
    text: str
    vehicles: tuple[CatalogVehicle, ...]


@dataclass(frozen=True)
class ContextualVehicleEvidence:
    vehicle_id: UUID
    request_key: str
    selection_key: str
    selection_message_id: UUID


class SuggestedReply(BaseModel):
    suggested_reply: str | None
    supporting_resource_ids: list[UUID]
    human_assistance_required: bool
    _automatic_item: ItemView | None = PrivateAttr(default=None)
    _automatic_photos: tuple[tuple[ItemView, CatalogResource], ...] = PrivateAttr(default=())
    _automatic_resource: CatalogResource | None = PrivateAttr(default=None)
    _catalog_send: CatalogSend | None = PrivateAttr(default=None)
    _contextual_vehicle: ContextualVehicleEvidence | None = PrivateAttr(default=None)
    _withdrawn: bool = PrivateAttr(default=False)
    _assistance: set[AssistanceSignal] = PrivateAttr(default_factory=set)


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


class AutomaticAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    language: Literal["darija", "arabizi", "fr"]
    vehicle_id: ResourceID | None
    vehicle_evidence: Draft | None = None
    item_id: ResourceID
    use: Literal["greeting", "presentation_audio", "information"]


class VehiclePhotosAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    vehicle_id: ResourceID

class CatalogAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    intent: Literal["list_models", "ask_model", "select_model"]
    language: Literal["darija", "arabizi", "fr"]
    vehicle_ids: list[ResourceID] = Field(max_length=5)
    vehicle_evidence: Draft | None = None

    @model_validator(mode="after")
    def validate_selection(self) -> "CatalogAction":
        count = len(self.vehicle_ids)
        if len(set(self.vehicle_ids)) != count:
            raise ValueError("Catalog vehicle IDs must be unique.")
        if self.intent == "select_model" and count == 1:
            return self
        if self.vehicle_evidence is None and (
            (self.intent == "list_models" and count > 0) or (self.intent == "ask_model" and count == 0)
        ):
            return self
        raise ValueError("Invalid catalog selection.")


class AutomaticReplyProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision: Literal[
        "send_approved_item",
        "send_vehicle_photos",
        "send_catalog_reply",
        "human_review",
        "no_reply",
        "consent_withdrawn",
    ]
    # Validate these independently: a malformed draft must not become a send source,
    # and a malformed action must not discard a valid draft.
    action: object = None
    review_reply: object = None


class AutomaticSendEntry(BaseModel):
    id: UUID
    conversation_id: UUID | None
    source_message_id: UUID | None
    outcome: str
    delivery_status: str | None
    created_at: datetime


class AutomaticSendingStatus(BaseModel):
    enabled: bool
    test_recipient_configured: bool
    activity: list[AutomaticSendEntry]


class ProductionSendingAuthorization(PreparationSettings):
    confirm: StrictBool = False


class ProductionSendingAccount(BaseModel):
    id: UUID
    phone_number: str
    binding_verified: bool
    outbound_enabled: bool
    production_configured: bool
    authorized: bool


class ProductionSendingStatus(BaseModel):
    ai_blocker: str | None
    recovery_hold: bool
    accounts: list[ProductionSendingAccount]
