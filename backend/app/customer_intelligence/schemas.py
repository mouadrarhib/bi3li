import hashlib
import json
from datetime import UTC
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\p{L}\p{N}][\p{L}\p{N} '-]*$")]
FactField = Literal[
    "city",
    "model",
    "brand",
    "transmission",
    "fuel_type",
    "payment_method",
    "budget_max",
    "monthly_payment",
    "financing_duration",
    "has_trade_in",
]
OpportunityEventKind = Literal[
    "general_inquiry",
    "pricing_request",
    "financing_inquiry",
    "financing_blocked",
    "financing_approved",
    "deferred",
    "ready_to_purchase",
]
QuotationEventKind = Literal[
    "quotation_request",
    "quotation_withdrawn",
    "quotation_delivered",
]
ContactEventKind = Literal["call_requested", "call_refused"]
EventKind = Literal[OpportunityEventKind, QuotationEventKind, ContactEventKind]


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class Source(_ContractModel):
    source_message_id: Identifier
    source_part: Literal["text", "voice_transcript"]
    revision: int = Field(ge=1)

    @property
    def key(self) -> tuple[str, str]:
        return self.source_message_id, self.source_part


class Message(Source):
    speaker: Literal["customer", "salesperson"]
    text: str = Field(min_length=1, max_length=8192, pattern=r"^[^\x00]*$")
    reply_to: Identifier | None = None


class Claim(Source):
    evidence: str = Field(min_length=1, max_length=8192)


class Fact(Claim):
    field: FactField
    value: Name | int | bool
    vehicle: Name | None = None

    @model_validator(mode="after")
    def validate_value(self) -> "Fact":
        if self.field in ("budget_max", "monthly_payment", "financing_duration"):
            if type(self.value) is not int or not 0 < self.value <= 100_000_000:
                raise ValueError("Expected a positive integer.")
        elif self.field == "has_trade_in":
            if type(self.value) is not bool:
                raise ValueError("Expected a boolean.")
        elif not isinstance(self.value, str) or self.value.strip() != self.value:
            raise ValueError("Expected a name.")
        if (self.field in ("brand", "transmission", "fuel_type")) != (self.vehicle is not None):
            raise ValueError("Only vehicle attributes require a model.")
        return self


class Event(Claim):
    kind: EventKind


# Version 2 is the application contract. Legacy vocabulary above is for the old provider format.
MAX_OPERATIONS = 64
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]
ShortText = Annotated[Text, Field(max_length=120)]
Detail = Annotated[Text, Field(max_length=500)]
Action = Literal[
    "call",
    "message",
    "email",
    "meeting",
    "test_drive",
    "quotation",
    "showroom_visit",
    "financing_discussion",
    "other",
]


class LocalReference(_ContractModel):
    """Output-local alias of the operation declaring a new entity, never a database ID."""

    local: Identifier


# A string is always an existing handle supplied by the caller. Unknown handles never create.
Reference = Identifier | LocalReference


class _OptionalTarget(_ContractModel):
    opportunity_id: Reference | None = None
    vehicle_id: Reference | None = None

    @model_validator(mode="after")
    def check_parent(self) -> "_OptionalTarget":
        if self.vehicle_id is not None and self.opportunity_id is None:
            raise ValueError("A vehicle requires its opportunity.")
        return self


class _OpportunityTarget(_OptionalTarget):
    """Omit vehicle_id for opportunity-wide information; never infer it from a name."""

    opportunity_id: Reference


class _VehicleTarget(_OpportunityTarget):
    vehicle_id: Reference


class ProfileNameFact(_ContractModel):
    field: Literal["first_name", "last_name", "profession", "company_name"]
    value: Annotated[Text, Field(max_length=255)]


class EmailFact(_ContractModel):
    field: Literal["email"]
    value: str = Field(
        pattern=r"^\[email_[1-9][0-9]{0,5}\]$", description="Source-local email token."
    )


class CityFact(_ContractModel):
    field: Literal["city", "neighborhood"]
    value: ShortText


class CustomerTypeFact(_ContractModel):
    field: Literal["customer_type"]
    value: Literal["individual", "business", "other"]


class LanguageFact(_ContractModel):
    field: Literal["preferred_language"]
    value: Annotated[Text, Field(max_length=35)]


class ProfileDetailFact(_ContractModel):
    field: Literal["preferred_contact_time", "current_vehicle", "notes"]
    value: Detail


class BankRelationshipFact(_ContractModel):
    field: Literal["bank_relationship"]
    value: ShortText


class BankAccountActivityFact(_ContractModel):
    field: Literal["bank_account_activity"]
    value: Literal["active", "inactive", "no_account"]


class VehicleNameFact(_VehicleTarget):
    field: Literal["brand", "model", "trim", "color"]
    value: ShortText
    catalog_vehicle_id: UUID | None = None

    @model_validator(mode="after")
    def model_only_catalog_reference(self) -> "VehicleNameFact":
        if self.catalog_vehicle_id is not None and self.field != "model":
            raise ValueError("Only model evidence can resolve a catalog vehicle.")
        return self


class OptionsFact(_VehicleTarget):
    field: Literal["desired_options"]
    value: list[Detail] = Field(min_length=1, max_length=12)


class CompetitorFact(_VehicleTarget):
    field: Literal["is_competitor"]
    value: bool


class InterestFact(_VehicleTarget):
    field: Literal["interest_level"]
    value: Literal["low", "medium", "high"]


class TransmissionFact(_VehicleTarget):
    field: Literal["transmission"]
    value: Literal["automatic", "manual", "other"]


class FuelFact(_VehicleTarget):
    field: Literal["fuel_type"]
    value: Literal["diesel", "petrol", "hybrid", "plug_in_hybrid", "electric", "other"]


class PaymentMethodFact(_OpportunityTarget):
    field: Literal["payment_method"]
    value: Literal["cash", "financing", "leasing", "other"]


class MoneyFact(_OpportunityTarget):
    """MAD, either whole dirhams or a decimal string. Never round a floating-point amount."""

    field: Literal["budget_min", "budget_max", "down_payment", "monthly_payment"]
    value: (
        Annotated[int, Field(ge=0, lt=10**12)]
        | Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?$")]
    )
    currency: Literal["MAD"]
    currency_source_message_id: Identifier


class FinancingDurationFact(_OpportunityTarget):
    field: Literal["financing_duration"]
    value: int = Field(gt=0, le=2_147_483_647, description="Number of months.")


class FinancingApplicationFact(_OpportunityTarget):
    """What the customer reports about an application, not a lender decision."""

    field: Literal["financing_application_status"]
    value: Literal[
        "not_submitted", "submitted", "under_review", "withdrawn",
        "approval_reported", "decline_reported",
    ]


class QuantityFact(_OpportunityTarget):
    field: Literal["quantity"]
    value: int = Field(gt=0, le=2_147_483_647)


SupportingDocumentType = Literal[
    "employment_certificate", "employment_contract", "income_proof", "bank_statement",
    "identity_document", "other",
]
SupportingDocumentStatus = Literal["reported_available", "reported_missing", "planned"]


class ScopedPurchaseFact(_OpportunityTarget):
    field: Literal[
        "intended_usage", "eligibility_support", "customer_reported_progress",
        "salesperson_reported_progress",
    ]
    value: Detail

    document_type: SupportingDocumentType | None = None
    document_status: SupportingDocumentStatus | None = None

    @model_validator(mode="after")
    def check_document_report(self) -> "ScopedPurchaseFact":
        if self.document_type is not None or self.document_status is not None:
            if self.field != "eligibility_support" or self.document_type is None or self.document_status is None:
                raise ValueError("Structured document reports require both fields on eligibility support.")
        return self


class _PlanOnly(_ContractModel):
    opportunity_id: Reference


class TradeInFact(_PlanOnly):
    field: Literal["has_trade_in"]
    value: bool


class PurchaseDetailFact(_PlanOnly):
    field: Literal["purchase_timeline", "purchase_motivation", "decision_maker"]
    value: Detail


class ReportedStageFact(_PlanOnly):
    """An explicitly reported stage, not authority to change the sales pipeline."""

    field: Literal["sales_stage"]
    value: Literal["new", "qualified", "test_drive", "proposal", "negotiation", "won", "lost"]


FactPayload = Annotated[
    ProfileNameFact
    | EmailFact
    | CityFact
    | CustomerTypeFact
    | LanguageFact
    | ProfileDetailFact
    | BankRelationshipFact
    | BankAccountActivityFact
    | VehicleNameFact
    | OptionsFact
    | CompetitorFact
    | InterestFact
    | TransmissionFact
    | FuelFact
    | PaymentMethodFact
    | MoneyFact
    | FinancingDurationFact
    | FinancingApplicationFact
    | QuantityFact
    | ScopedPurchaseFact
    | TradeInFact
    | PurchaseDetailFact
    | ReportedStageFact,
    Field(discriminator="field"),
]


class ContactEvent(_ContractModel):
    """Call requests and refusals apply to the contact across opportunities."""

    kind: ContactEventKind


class ContactDirective(_ContractModel):
    """Permission is separate from requesting an action or agreeing to an appointment."""

    kind: Literal["contact_directive"]
    action: Literal[Action, "all"]
    allowed: bool


class OpportunityEvent(_OpportunityTarget):
    kind: Literal[
        OpportunityEventKind,
        "test_drive_request",
        "negotiation",
        "no_longer_interested",
        "within_7_days",
        "within_30_days",
        "within_90_days",
        "over_90_days",
        "funds_available",
        "engaged",
        "showroom_visit_request",
        "financing_discussion_request",
    ]


class ComparisonEvent(_PlanOnly):
    kind: Literal["vehicle_comparison"]
    vehicle_ids: list[Reference] = Field(min_length=2, max_length=8)


class NewQuotation(_ContractModel):
    """Use the enclosing request's operation_id as the local quotation handle."""

    create: Literal["quotation"]


class QuotationRequest(_OpportunityTarget):
    kind: Literal["quotation_request"]
    quotation_id: Identifier | NewQuotation


class QuotationEvent(_OpportunityTarget):
    kind: Literal["quotation_delivered", "quotation_withdrawn"]
    quotation_id: Reference


class InsightEvent(_OptionalTarget):
    kind: Literal["insight"]
    category: Literal["need", "preference", "objection", "buying_signal", "other"]
    content: Detail


class DetailEvent(_OptionalTarget):
    """One sourced observation, not a cumulative summary or recommended decision."""

    kind: Literal[
        "requirement",
        "vehicle_preference",
        "budget",
        "financing",
        "objection",
        "buying_signal",
        "unanswered_question",
        "missing_information",
    ]
    content: Detail


class ActionEvent(_OptionalTarget):
    kind: Literal["action_requested", "salesperson_commitment"]
    action: Action
    content: Detail
    suggested_at: AwareDatetime | None = None


class AppointmentEvent(_OptionalTarget):
    kind: Literal["appointment_proposed", "agreed_appointment"]
    appointment_action: Action
    appointment_at: AwareDatetime | None = None


EventPayload = Annotated[
    ContactEvent
    | ContactDirective
    | OpportunityEvent
    | ComparisonEvent
    | QuotationRequest
    | QuotationEvent
    | InsightEvent
    | DetailEvent
    | ActionEvent
    | AppointmentEvent,
    Field(discriminator="kind"),
]


class _Operation(Claim):
    """Subject identifies whose fact or action this is, independently of the source speaker."""

    operation_id: Identifier = Field(description="Output-local alias only, not an idempotency key.")
    subject: Literal["customer", "salesperson", "third_party", "unknown"]
    modality: Literal[
        "asserted",
        "hypothetical",
        "conditional",
        "negated",
        "uncertain",
        "question",
        "reported",
        "quoted",
        "historical",
        "planned",
    ]
    basis: Literal["confirmed", "inferred"]
    confidence_score: float = Field(ge=0, le=1, allow_inf_nan=False)
    context_sources: list[Source] | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="Background references only; never substitute for the primary new citation.",
    )
    evidence: str = Field(
        min_length=1,
        max_length=8192,
        pattern=r"^[^\x00]*[^\s\x00][^\x00]*$",
        description="Verbatim supporting excerpt from the cited message part and revision.",
    )


class _Revision(_Operation):
    target_operation_id: Identifier = Field(
        description="Backend-issued stable key of a prior operation in this conversation."
    )


class _Declaration(_Operation):
    evidence_start: int = Field(
        ge=0,
        lt=8192,
        description="Zero-based Unicode offset of the entity mention in the cited source part.",
    )


class CreateOpportunity(_Declaration):
    operation: Literal["create_opportunity"]


class CreateVehicle(_Declaration):
    operation: Literal["create_vehicle"]
    opportunity_id: Reference


class SetFact(_Operation):
    operation: Literal["set_fact"]
    fact: FactPayload


class CorrectFact(_Revision):
    operation: Literal["correct_fact"]
    fact: FactPayload


class ClearFact(_Revision):
    """Explicitly clear the referenced value; omission means no change."""

    operation: Literal["clear_fact"]


class RecordEvent(_Operation):
    operation: Literal["record_event"]
    event: EventPayload


class CorrectEvent(_Revision):
    operation: Literal["correct_event"]
    event: EventPayload


Resolution = Literal["answered", "fulfilled", "completed", "cancelled", "withdrawn", "declined"]


class ResolveEvent(_Revision):
    """A new outcome for a real prior event, not a correction of the original evidence."""

    operation: Literal["resolve_event"]
    resolution: Resolution


class Retract(_Revision):
    """Remove an erroneous prior assertion. An actual withdrawal is a new commercial event."""

    operation: Literal["retract"]


Operation = Annotated[
    CreateOpportunity
    | CreateVehicle
    | SetFact
    | CorrectFact
    | ClearFact
    | RecordEvent
    | CorrectEvent
    | ResolveEvent
    | Retract,
    Field(discriminator="operation"),
]


class QuotationOwner(_ContractModel):
    opportunity_id: Identifier
    vehicle_id: Identifier | None = None


class ReferenceCatalog(_ContractModel):
    """Caller-owned, conversation-scoped handles. Never part of a provider response."""

    conversation_id: Identifier
    new_sources: list[Message]
    background_sources: list[Source] = Field(default_factory=list)
    opportunity_ids: frozenset[Identifier] = frozenset()
    vehicle_owners: dict[Identifier, Identifier] = Field(default_factory=dict)
    quotation_owners: dict[Identifier, QuotationOwner] = Field(default_factory=dict)
    prior_operations: dict[Identifier, Literal["fact", "event", "entity"]] = Field(
        default_factory=dict
    )


def _check_evidence(item: Operation) -> None:
    if any(c.key == item.key and c.revision == item.revision for c in item.context_sources or ()):
        raise ValueError("The primary source cannot also be background.")
    if isinstance(item, (SetFact, CorrectFact)):
        fact = item.fact
        if (
            isinstance(fact, MoneyFact)
            and fact.currency_source_message_id != item.source_message_id
        ):
            raise ValueError("The amount and its MAD currency must share a source.")
        if isinstance(fact, (EmailFact, ReportedStageFact)) and item.basis != "confirmed":
            raise ValueError("Email and stage require confirmed evidence.")
    if isinstance(item, (RecordEvent, CorrectEvent)):
        event = item.event
        if isinstance(event, (ContactDirective, ContactEvent)) and item.basis != "confirmed":
            raise ValueError("Contact directives require confirmed evidence.")
        if (
            isinstance(event, AppointmentEvent)
            and event.kind == "agreed_appointment"
            and (item.basis != "confirmed" or item.modality != "asserted")
        ):
            raise ValueError("Only a confirmed agreement can be an agreed appointment.")


def _check_source(item: Operation, sources: dict[tuple[str, str], Message]) -> None:
    message = sources.get(item.key)
    if not message or item.revision != message.revision or item.evidence not in message.text:
        raise ValueError("The primary citation must match new evidence at the supplied revision.")
    if isinstance(item, _Declaration) and not message.text.startswith(
        item.evidence, item.evidence_start
    ):
        raise ValueError("Entity evidence does not match its source offset.")
    if (
        isinstance(item, (SetFact, CorrectFact))
        and item.subject == "customer"
        and item.basis == "confirmed"
        and message.speaker != "customer"
    ):
        raise ValueError("Confirmed customer facts require customer evidence.")
    if (
        isinstance(item, (SetFact, CorrectFact))
        and isinstance(item.fact, EmailFact)
        and (message.speaker != "customer" or item.fact.value not in item.evidence)
    ):
        raise ValueError("Email tokens must come from the cited customer excerpt.")
    if isinstance(item, (RecordEvent, CorrectEvent)):
        kind = item.event.kind
        if (
            kind in ("quotation_delivered", "salesperson_commitment")
            and message.speaker != "salesperson"
        ):
            raise ValueError("Delivery or commitment requires a salesperson source.")
        customer_event = isinstance(
            item.event,
            (ContactDirective, ContactEvent, OpportunityEvent, ComparisonEvent, QuotationRequest),
        ) or kind in ("agreed_appointment", "quotation_withdrawn", "action_requested")
        if customer_event and message.speaker != "customer":
            raise ValueError("This action requires a customer source.")


def _check_prior(item: _Revision, catalog: ReferenceCatalog) -> None:
    kind = catalog.prior_operations.get(item.target_operation_id)
    if not kind:
        raise ValueError("Unknown prior operation.")
    if isinstance(item, (CorrectFact, ClearFact)) and kind != "fact":
        raise ValueError("A fact reference is required.")
    if isinstance(item, (CorrectEvent, ResolveEvent)) and kind != "event":
        raise ValueError("An event reference is required.")


def creation_order(item: Operation) -> int:
    if isinstance(item, CreateOpportunity):
        return 0
    if isinstance(item, CreateVehicle):
        return 1
    if isinstance(item, (RecordEvent, CorrectEvent)) and isinstance(item.event, QuotationRequest):
        return 2
    return 3


class _Bindings:
    """Resolve explicit links in dependency order; no name matching or fallback creation."""

    def __init__(self, catalog: ReferenceCatalog | None) -> None:
        self.catalog = catalog
        self.keys: dict[str, str] = {}
        self.opportunities: set[str] = set()
        self.vehicles: dict[str, str] = {}
        self.quotations: dict[str, QuotationOwner] = {}

    def opportunity(self, ref: Reference) -> str:
        if isinstance(ref, LocalReference):
            if ref.local not in self.opportunities:
                raise ValueError("Missing local opportunity declaration.")
            return self.keys[ref.local]
        if self.catalog and ref not in self.catalog.opportunity_ids:
            raise ValueError("Unknown existing opportunity.")
        return ref

    def vehicle(self, ref: Reference, owner: str) -> str:
        if isinstance(ref, LocalReference):
            if self.vehicles.get(ref.local) != owner:
                raise ValueError("Unknown or mismatched local vehicle.")
            return self.keys[ref.local]
        if self.catalog and self.catalog.vehicle_owners.get(ref) != owner:
            raise ValueError("Unknown or mismatched existing vehicle.")
        return ref

    def quotation(self, ref: Reference, owner: QuotationOwner) -> str:
        if isinstance(ref, LocalReference):
            if self.quotations.get(ref.local) != owner:
                raise ValueError("Unknown or mismatched local quotation.")
            return self.keys[ref.local]
        if self.catalog and self.catalog.quotation_owners.get(ref) != owner:
            raise ValueError("Unknown or mismatched existing quotation.")
        return ref

    def bind(self, item: Operation) -> None:
        # Canonical payloads exclude provider labels, confidence and excerpt wording.
        data = item.model_dump(
            mode="json",
            exclude_none=True,
            exclude={"operation_id", "evidence", "confidence_score", "context_sources"},
        )
        if isinstance(item, CreateOpportunity):
            self.opportunities.add(item.operation_id)
        elif isinstance(item, CreateVehicle):
            owner = self.opportunity(item.opportunity_id)
            self.vehicles[item.operation_id] = owner
            data["opportunity_id"] = owner
        elif isinstance(item, (SetFact, CorrectFact)):
            self._target(item.fact, data["fact"], item.operation_id)
        elif isinstance(item, (RecordEvent, CorrectEvent)):
            self._target(item.event, data["event"], item.operation_id)
        if self.catalog and isinstance(item, _Revision):
            _check_prior(item, self.catalog)
        scope = self.catalog.conversation_id if self.catalog else None
        canonical = json.dumps(["v2", scope, data], sort_keys=True, separators=(",", ":"))
        self.keys[item.operation_id] = hashlib.sha256(canonical.encode()).hexdigest()

    def _target(self, payload: FactPayload | EventPayload, data: dict, alias: str) -> None:
        if isinstance(payload, AppointmentEvent) and payload.appointment_at:
            data["appointment_at"] = payload.appointment_at.astimezone(UTC).isoformat()
        if isinstance(payload, ActionEvent) and payload.suggested_at:
            data["suggested_at"] = payload.suggested_at.astimezone(UTC).isoformat()
        if not isinstance(payload, (_PlanOnly, _OptionalTarget)) or not payload.opportunity_id:
            return
        owner = self.opportunity(payload.opportunity_id)
        data["opportunity_id"] = owner
        if isinstance(payload, _OptionalTarget) and payload.vehicle_id:
            data["vehicle_id"] = self.vehicle(payload.vehicle_id, owner)
        if isinstance(payload, ComparisonEvent):
            vehicles = sorted(self.vehicle(ref, owner) for ref in payload.vehicle_ids)
            if len(vehicles) != len(set(vehicles)):
                raise ValueError("A comparison requires distinct vehicles.")
            data["vehicle_ids"] = vehicles
        if isinstance(payload, (QuotationRequest, QuotationEvent)):
            target = QuotationOwner(opportunity_id=owner, vehicle_id=data.get("vehicle_id"))
            if isinstance(payload.quotation_id, NewQuotation):
                self.quotations[alias] = target
            else:
                data["quotation_id"] = self.quotation(payload.quotation_id, target)
        if isinstance(payload, MoneyFact):
            data["value"] = format(Decimal(payload.value), ".2f")
        if isinstance(payload, OptionsFact):
            data["value"] = sorted(payload.value)


class CustomerIntelligenceV2(_ContractModel):
    """Atomic proposals. Parsing checks local structure; bind before accepting external IDs."""

    schema_version: Literal["2"]
    operations: list[Operation] = Field(max_length=MAX_OPERATIONS)

    @model_validator(mode="after")
    def check_references(self) -> "CustomerIntelligenceV2":
        ids = {item.operation_id for item in self.operations}
        if len(ids) != len(self.operations):
            raise ValueError("Operation IDs must be unique within the output.")
        if any(
            isinstance(item, _Revision) and item.target_operation_id in ids
            for item in self.operations
        ):
            raise ValueError("Corrections and retractions must refer to a prior output.")
        for item in self.operations:
            _check_evidence(item)
        self._keys(None)
        return self

    def operation_keys(self, catalog: ReferenceCatalog) -> dict[str, str]:
        """Map local labels to stable conversation-scoped keys, including new entity handles.

        Callers supply stable existing handles, never transient prompt positions. A create
        operation's key can be used as its entity handle after acceptance. Subsequent
        corrections reference prior keys, not local aliases. This method performs no I/O.
        """
        return self._keys(catalog)

    def _keys(self, catalog: ReferenceCatalog | None) -> dict[str, str]:
        bindings = _Bindings(catalog)
        sources = {m.key: m for m in catalog.new_sources} if catalog else {}
        if catalog and len(sources) != len(catalog.new_sources):
            raise ValueError("Supply only the current revision of each source part.")
        if catalog and any(
            c.key in sources and c.revision == sources[c.key].revision
            for c in catalog.background_sources
        ):
            raise ValueError("New evidence and background must be disjoint.")
        for item in sorted(self.operations, key=creation_order):
            if catalog:
                _check_source(item, sources)
                if any(c not in catalog.background_sources for c in item.context_sources or ()):
                    raise ValueError("Unknown background source.")
            bindings.bind(item)
        if len(set(bindings.keys.values())) != len(self.operations):
            raise ValueError("Duplicate operation under different local aliases.")
        return bindings.keys
