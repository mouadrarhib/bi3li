from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.resource_library.schemas import ItemKind

MAX_RECOMMENDATIONS = 5
MAX_CANDIDATES_PER_ITEM = 3
CatalogID = Annotated[UUID, Field(strict=False)]


class RecommendationIntent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    intent: Literal[
        "resource_request", "vehicle_comparison", "ambiguous", "human_assistance", "other"
    ]
    vehicle_id: CatalogID | None
    human_assistance_required: bool


class ResourceRecommendation(RecommendationIntent):
    recommended_resource_ids: list[CatalogID] = Field(max_length=MAX_RECOMMENDATIONS)


class RequestedItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    vehicle_id: CatalogID | None
    topic: str = Field(min_length=1, max_length=120, pattern=r"\S")
    format: Annotated[ItemKind, Field(strict=False)] | None
    candidate_resource_ids: list[CatalogID] = Field(max_length=MAX_CANDIDATES_PER_ITEM)


class RecommendationProposal(RecommendationIntent):
    requested_items: list[RequestedItem] = Field(max_length=MAX_RECOMMENDATIONS)
    vehicle_evidence: str | None = Field(default=None, min_length=1, max_length=360)


class RecommendationFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["select", "dismiss"]
    selected_resource_ids: list[UUID] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_selection(self) -> "RecommendationFeedback":
        if bool(self.selected_resource_ids) != (self.action == "select"):
            raise ValueError("Only a selection must include resources.")
        return self


class RecommendationCorrection(BaseModel):
    suggested_resource_id: UUID
    suggested_title: str | None
    selected_resource_id: UUID
    selected_title: str | None
    count: int


class RecommendationFeedbackSummary(BaseModel):
    accepted: int
    dismissed: int
    replaced: int
    acceptance_rate: float | None
    corrections: list[RecommendationCorrection]
