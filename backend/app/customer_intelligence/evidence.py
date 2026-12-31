"""Bind structured proposals to the caller's evidence and entity catalog."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.customer_intelligence.contract import Proposals
from app.customer_intelligence.local_references import Normalization, normalize_local_references
from app.customer_intelligence.schemas import (
    ActionEvent,
    BankRelationshipFact,
    ClearFact,
    ComparisonEvent,
    CorrectEvent,
    CorrectFact,
    CreateOpportunity,
    CreateVehicle,
    CustomerIntelligenceV2,
    InsightEvent,
    InterestFact,
    LocalReference,
    Message,
    NewQuotation,
    Operation,
    QuotationOwner,
    RecordEvent,
    ReferenceCatalog,
    ScopedPurchaseFact,
    SetFact,
    Source,
    creation_order,
)

MIN_CONFIDENCE = 0.8


@dataclass(frozen=True)
class InboxSource:
    """Trusted inbox metadata, never part of a V2 proposal or its stable identity."""

    timestamp: datetime
    message_id: UUID


@dataclass(frozen=True)
class Bound:
    key: str
    operation: Operation
    opportunity_id: str | None
    vehicle_id: str | None
    quotation_id: str | None
    compared: tuple[str, ...] = ()
    inbox: InboxSource | None = field(default=None, compare=False, repr=False)

    @property
    def scope(self) -> tuple[str | None, str | None]:
        return self.opportunity_id, self.vehicle_id

    @property
    def source_message_id(self) -> str:
        return self.operation.source_message_id

    @property
    def field(self) -> str | None:
        if isinstance(self.operation, (SetFact, CorrectFact)):
            return self.operation.fact.field
        return None

    @property
    def value(self) -> str | int | bool | list[str] | None:
        if isinstance(self.operation, (SetFact, CorrectFact)):
            return self.operation.fact.value
        return None

    @property
    def kind(self) -> str | None:
        if isinstance(self.operation, (RecordEvent, CorrectEvent)):
            return self.operation.event.kind
        return None


@dataclass(frozen=True)
class Review:
    message: Message
    operations: tuple[Bound, ...]
    issues: tuple[str, ...]
    automatic_review_safe: bool = field(default=False, compare=False)
    normalizations: tuple[Normalization, ...] = ()

    @property
    def keys(self) -> dict[str, str]:
        return {item.operation.operation_id: item.key for item in self.operations}


def _allowed(op: Operation, message: Message) -> bool:
    if op.subject != message.speaker or op.confidence_score < MIN_CONFIDENCE:
        return False
    payload = _payload(op)
    kind = getattr(payload, "kind", None)
    if op.basis == "inferred" and not isinstance(payload, (InterestFact, InsightEvent)):
        return False
    if op.modality == "question":
        return message.speaker == "customer" and kind in {
            "pricing_request",
            "general_inquiry",
            "financing_inquiry",
            "unanswered_question",
        }
    if op.modality == "planned":
        return kind in {"salesperson_commitment", "appointment_proposed"}
    if op.modality != "asserted":
        return False
    if isinstance(payload, ScopedPurchaseFact) and payload.field != "intended_usage":
        expected = "salesperson" if payload.field == "salesperson_reported_progress" else "customer"
        return message.speaker == expected and payload.value in op.evidence
    if message.speaker == "salesperson":
        return kind in {
            "salesperson_commitment",
            "quotation_delivered",
            "appointment_proposed",
        } or isinstance(op, ClearFact) or op.operation in {"resolve_event", "retract"}
    if isinstance(payload, BankRelationshipFact):
        return payload.value in op.evidence
    if isinstance(payload, ActionEvent) and payload.kind == "action_requested":
        # A generic action cannot stand in for an owned quotation or call consent.
        return payload.action not in {"quotation", "call"}
    if isinstance(op, (SetFact, CorrectFact)) and op.fact.field in {
        "first_name",
        "last_name",
        "city",
        "neighborhood",
        "company_name",
        "brand",
        "model",
        "trim",
    }:
        # Literal copy integrity only. No vocabulary, translation or intent detection.
        return str(op.fact.value) in op.evidence
    return True


def _payload(op: Operation):
    if isinstance(op, (SetFact, CorrectFact)):
        return op.fact
    if isinstance(op, (RecordEvent, CorrectEvent)):
        return op.event
    return op


def _dependencies(op: Operation) -> set[str]:
    payload = _payload(op)
    refs = [
        getattr(payload, name, None) for name in ("opportunity_id", "vehicle_id", "quotation_id")
    ]
    if isinstance(payload, ComparisonEvent):
        refs.extend(payload.vehicle_ids)
    return {ref.local for ref in refs if isinstance(ref, LocalReference)}


def _bind(op: Operation, keys: dict[str, str], inbox: InboxSource | None) -> Bound:
    key = keys[op.operation_id]
    payload = _payload(op)

    def resolve(ref) -> str | None:
        if isinstance(ref, LocalReference):
            return keys[ref.local]
        if isinstance(ref, NewQuotation):
            return key
        return ref

    return Bound(
        key,
        op,
        key
        if isinstance(op, CreateOpportunity)
        else resolve(getattr(payload, "opportunity_id", None)),
        key if isinstance(op, CreateVehicle) else resolve(getattr(payload, "vehicle_id", None)),
        resolve(getattr(payload, "quotation_id", None)),
        tuple(resolve(ref) for ref in payload.vehicle_ids)
        if isinstance(payload, ComparisonEvent)
        else (),
        inbox,
    )


def bind_receipt(
    message: Message,
    document: CustomerIntelligenceV2,
    issues: tuple[str, ...],
    inbox: InboxSource,
    catalog: ReferenceCatalog,
) -> Review:
    """Verify immutable evidence against issued handles, independently of its current effect."""
    keys = document.operation_keys(catalog)
    if not all(_allowed(op, message) for op in document.operations):
        raise ValueError("Unsupported stored evidence.")
    operations = tuple(_bind(op, keys, inbox) for op in document.operations)
    return Review(message, operations, issues)


def receipt_catalog(
    conversation_id: str, message: Message, prior: Sequence[Review]
) -> ReferenceCatalog:
    """The receipt ledger retains even superseded handles. Live admission uses state.catalog."""
    operations = [item for receipt in prior for item in receipt.operations]
    return ReferenceCatalog(
        conversation_id=conversation_id,
        new_sources=[message],
        background_sources=[
            Source(
                source_message_id=r.message.source_message_id,
                source_part=r.message.source_part,
                revision=r.message.revision,
            )
            for r in prior
        ],
        opportunity_ids=frozenset(
            i.key for i in operations if isinstance(i.operation, CreateOpportunity)
        ),
        vehicle_owners={
            i.key: i.opportunity_id for i in operations if isinstance(i.operation, CreateVehicle)
        },
        quotation_owners={
            i.quotation_id: QuotationOwner(opportunity_id=i.opportunity_id, vehicle_id=i.vehicle_id)
            for i in operations
            if i.kind == "quotation_request"
        },
        prior_operations={
            i.key: "fact" if i.field else "event" if i.kind else "entity" for i in operations
        },
    )


FUNDING = {"financing_approved", "financing_blocked", "funds_available"}
TIMELINE = {"within_7_days", "within_30_days", "within_90_days", "over_90_days", "deferred"}
CONTACT = {"call_requested", "call_refused", "contact_directive"}


def _exclusive(item: Bound) -> tuple | None:
    op = item.operation
    if item.field:
        return ("field", item.scope, item.field)
    if item.kind in CONTACT:
        return ("permission", getattr(op.event, "action", "call"))
    if item.kind in {"quotation_delivered", "quotation_withdrawn"}:
        return ("resolution", item.quotation_id)
    if item.kind in FUNDING:
        return ("funding", item.scope)
    if item.kind in {"ready_to_purchase", "no_longer_interested", "deferred"}:
        return ("intent", item.scope)
    return None


def denies_contact(item: Bound) -> bool:
    return item.kind == "call_refused" or (
        item.kind == "contact_directive" and not item.operation.event.allowed
    )


def _remove_conflicts(accepted: dict[str, Bound], issues: list[str]) -> None:
    groups = defaultdict(set)
    budgets = defaultdict(list)
    for item in accepted.values():
        group = _exclusive(item)
        if group:
            groups[group].add(item.key)
        if item.kind in TIMELINE:
            groups["timeline", item.scope].add(item.key)
        if item.field in {"budget_min", "budget_max"}:
            budgets[item.scope].append(item)
        if target := getattr(item.operation, "target_operation_id", None):
            groups["revision", target].add(item.key)
    deny_all = any(
        denies_contact(item) and getattr(item.operation.event, "action", None) == "all"
        for item in accepted.values()
    )
    rejected = set()
    for group, keys in groups.items():
        permission = group[0] == "permission"
        if len(keys) > 1 or (permission and deny_all):
            if permission and not deny_all and not any(denies_contact(accepted[k]) for k in keys):
                continue
            rejected.update(k for k in keys if not permission or not denies_contact(accepted[k]))
    for bounds in budgets.values():
        # An ambiguous endpoint cannot supply the other side of a range. Never
        # choose the last proposal for a field just because it appeared last.
        if any(item.key in rejected for item in bounds):
            rejected.update(item.key for item in bounds)
        elif len(bounds) == 2:
            low, high = sorted(bounds, key=lambda item: item.field != "budget_min")
            if Decimal(low.value) > Decimal(high.value):
                rejected.update((low.key, high.key))
    if rejected:
        issues.append("contradictory_operations")
        for key in rejected:
            del accepted[key]


def reuse_local_receipt(receipt: Review) -> Review | None:
    """Reuse immutable binding when the receipt has no dependencies on the replay prefix."""
    operations = {item.key: item for item in receipt.operations}
    for item in receipt.operations:
        op = item.operation
        if (
            not isinstance(op, (CreateOpportunity, CreateVehicle, SetFact, RecordEvent))
            or op.context_sources
            or any(
                key is not None and key not in operations
                for key in (*item.scope, *item.compared, item.quotation_id)
            )
        ):
            return None
    # Binding already checked source citations, local declarations and operation keys.
    # Preserve the conflict check; mutable sales preconditions are still checked by admit().
    issues = list(receipt.issues)
    _remove_conflicts(operations, issues)
    return Review(receipt.message, tuple(operations.values()), tuple(issues))


def review(
    message: Message,
    proposals: Proposals,
    catalog: ReferenceCatalog,
    inbox: InboxSource | None = None,
) -> Review:
    """Validate each operation with its transitive local dependencies, never with unrelated siblings."""
    issues = list(proposals.issues)
    accepted: dict[str, Bound] = {}
    closures: dict[str, dict[str, Operation]] = {}
    counts = Counter(op.operation_id for op in proposals.operations)
    declarations: dict[str, Operation] = {}
    normalizations = []
    # Equivalent atoms share a key even when their background citations differ.
    # Prefer direct evidence, then a stable tie-break, before de-duplication.
    for op in sorted(
        proposals.operations,
        key=lambda op: (
            creation_order(op),
            len(op.context_sources or ()),
            -op.confidence_score,
            op.operation_id,
        ),
    ):
        if not _allowed(op, message):
            issues.append("unsupported_classification")
            continue
        op, changes = normalize_local_references(op, declarations, catalog)
        try:
            batch = {}
            for alias in _dependencies(op):
                batch.update(closures[alias])
            batch[op.operation_id] = op
            keys = CustomerIntelligenceV2(
                schema_version="2", operations=list(batch.values())
            ).operation_keys(catalog)
            item = _bind(op, keys, inbox)
        except (KeyError, ValueError, OverflowError):
            issues.append("invalid_evidence_or_reference")
            continue
        normalizations.extend(changes)
        if item.key in accepted:
            issues.append("duplicate_operation")
            continue
        closures[op.operation_id] = batch
        if counts[op.operation_id] == 1 and creation_order(op) < 3:
            declarations[op.operation_id] = op
        accepted[item.key] = item
    _remove_conflicts(accepted, issues)
    return Review(message, tuple(accepted.values()), tuple(issues), normalizations=tuple(normalizations))
