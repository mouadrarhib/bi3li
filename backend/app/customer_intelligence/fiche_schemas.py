"""Public read models for the conversation client fiche."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

from app.customer_intelligence.outcomes import ProcessingOutcome
from app.customer_intelligence.sales_schemas import SalesAssistance
from app.customer_intelligence.schemas import SupportingDocumentStatus, SupportingDocumentType

type FactValue = str | int | bool | list[str]
type EvidenceMode = Literal["explicit", "inferred", "question", "planned"]
type InformationStatus = Literal[
    "explicit", "inferred", "question", "planned", "unknown", "disputed", "historical",
    "provider_metadata", "manual_override",
]


class FicheOwner(BaseModel):
    kind: Literal["contact", "conversation", "opportunity", "vehicle"]
    id: str
    opportunity_id: str | None = None


class FicheEvidence(BaseModel):
    message_id: UUID
    part: Literal["text", "voice_transcript"]
    revision: int
    excerpt: str
    timestamp: datetime
    speaker: Literal["customer", "salesperson"]
    mode: EvidenceMode
    excerpt_start: int | None = None


class FicheFact(BaseModel):
    field: str
    value: FactValue | None = None
    currency: Literal["MAD"] | None = None
    catalog_vehicle_id: UUID | None = None
    document_type: SupportingDocumentType | None = None
    document_status: SupportingDocumentStatus | None = None


class FicheObservation(FicheFact):
    status: InformationStatus
    observation_id: str | None = None
    evidence: FicheEvidence | None = None


class FicheField(FicheObservation):
    id: str
    owner: FicheOwner
    recorded_at: datetime | None = None
    conflicting_observation_ids: list[str] = Field(default_factory=list)
    editable: bool = False
    locked: bool = False
    intelligence: FicheObservation | None = None
    budget_range_conflict: bool = False
    verification_reference: str | None = None


class FieldValue(BaseModel):
    """An audit value and optional link to evidence, without copying the evidence."""

    value: FactValue | None = None
    currency: Literal["MAD"] | None = None
    observation_id: str | None = None


type EditAction = Literal["set", "clear", "unlock", "accept_city", "reject_city"]
type ObservationId = Annotated[str, StringConstraints(min_length=1, max_length=80)]
type EditReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]+$")
]


class EditFicheField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    action: EditAction
    expected_revision: StrictInt = Field(ge=0, le=2**63 - 1)
    value: FactValue | None = None
    reason: EditReason | None = None
    verification_reference: EditReason | None = None
    proposal_id: ObservationId | None = None

    @model_validator(mode="after")
    def check_action_value(self) -> "EditFicheField":
        if self.action == "set" and self.value is None:
            raise ValueError("Setting a field requires a value; use clear for a locked null.")
        if self.action != "set" and "value" in self.model_fields_set:
            raise ValueError("Only set accepts a value.")
        if (self.action in ("accept_city", "reject_city")) != (self.proposal_id is not None):
            raise ValueError("City decisions require a proposal ID.")
        return self


class ManualChange(BaseModel):
    field: str
    owner: FicheOwner
    action: EditAction
    previous: FieldValue
    result: FieldValue
    was_locked: bool
    reason: EditReason | None = None
    verification_reference: EditReason | None = None
    proposal_id: ObservationId | None = None


class FicheEventDetails(BaseModel):
    kind: str
    content: str | None = None
    category: str | None = None
    action: str | None = None
    allowed: bool | None = None
    suggested_at: datetime | None = None
    appointment_at: datetime | None = None
    quotation_id: str | None = None
    compared_vehicle_ids: list[str] = Field(default_factory=list)


class FicheEvent(FicheEventDetails):
    id: str
    owner: FicheOwner
    evidence: FicheEvidence


class FicheQuotation(BaseModel):
    id: str
    owner: FicheOwner
    status: Literal["open", "withdrawn", "fulfilled"]
    historical: bool
    request: FicheEvent
    outcome: FicheEvent | None = None


class FicheChange(BaseModel):
    id: str
    owner: FicheOwner
    action: Literal[
        "create_opportunity", "create_vehicle", "set_fact", "correct_fact", "clear_fact",
        "record_event", "correct_event", "resolve_event", "retract", "manual_city",
        "manual_set", "manual_clear", "manual_unlock", "manual_accept_city", "manual_reject_city",
    ]
    status: InformationStatus
    evidence: FicheEvidence | None = None
    recorded_at: datetime | None = None
    target_id: str | None = None
    retracted_by: str | None = None
    resolution: Literal[
        "answered", "fulfilled", "completed", "cancelled", "withdrawn", "declined"
    ] | None = None
    fact: FicheFact | None = None
    event: FicheEventDetails | None = None
    field_id: str | None = None
    previous: FieldValue | None = None
    result: FieldValue | None = None
    actor_id: UUID | None = None
    reason: str | None = None
    verification_reference: str | None = None
    was_locked: bool | None = None
    locked: bool | None = None


class FicheFieldHistory(BaseModel):
    revision: int
    current: FicheField
    history: list[FicheChange]


class FicheVehicle(BaseModel):
    id: str
    opportunity_id: str
    evidence: FicheEvidence
    fields: list[FicheField]
    financing: list[FicheField]
    follow_up_fields: list[FicheField]


class FicheOpportunity(BaseModel):
    id: str
    evidence: FicheEvidence
    fields: list[FicheField]
    financing: list[FicheField]
    follow_up_fields: list[FicheField]
    vehicles: list[FicheVehicle]


class FicheContact(BaseModel):
    id: UUID
    fields: list[FicheField]


class ClientFiche(BaseModel):
    conversation_id: UUID
    whatsapp_account_id: UUID
    revision: int
    contact: FicheContact
    profile: list[FicheField]
    opportunities: list[FicheOpportunity]
    qualification: list[FicheEvent]
    sales_progress: list[FicheEvent]
    quotations: list[FicheQuotation]
    follow_up: list[FicheEvent]
    follow_up_fields: list[FicheField]
    unanswered_questions: list[FicheEvent]
    other_events: list[FicheEvent]
    history: list[FicheChange]
    sales: SalesAssistance | None = None
    extraction_outcome: ProcessingOutcome | None = None
