from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_RECOMMENDATIONS = 5
CatalogID = Annotated[UUID, Field(strict=False)]


class ResourceRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    intent: Literal[
        "resource_request", "vehicle_comparison", "ambiguous", "human_assistance", "other"
    ]
    vehicle_id: CatalogID | None
    recommended_resource_ids: list[CatalogID] = Field(max_length=MAX_RECOMMENDATIONS)
    human_assistance_required: bool


class RecommendationProposal(ResourceRecommendation):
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
