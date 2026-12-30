"""Distinguish rejected sales bookkeeping from unresolved automatic-send evidence."""

from app.customer_intelligence.contract import Proposals
from app.customer_intelligence.evidence import MIN_CONFIDENCE, Bound, Review
from app.customer_intelligence.schemas import (
    ActionEvent,
    CreateOpportunity,
    CreateVehicle,
    CustomerIntelligenceV2,
    LocalReference,
    Operation,
    RecordEvent,
    ReferenceCatalog,
    ResolveEvent,
    SetFact,
)


def _message_request(op: Operation) -> bool:
    return (
        isinstance(op, RecordEvent)
        and isinstance(op.event, ActionEvent)
        and op.event.action == "message"
    )


def _is_bookkeeping_rejection(
    op: Operation, rejected: dict[str, Operation], history: dict[str, Bound]
) -> bool:
    if op.subject != "customer" or op.confidence_score < MIN_CONFIDENCE:
        return False
    if isinstance(op, ResolveEvent):
        target = history.get(op.target_operation_id)
        # Cancelling a prior media/message request is not cancelling contact consent.
        return (
            op.modality == "asserted"
            and op.basis == "inferred"
            and op.resolution == "cancelled"
            and target is not None
            and _message_request(target.operation)
        )
    if op.basis != "confirmed":
        return False
    if isinstance(op, (CreateOpportunity, CreateVehicle)):
        return op.modality == "question"
    if isinstance(op, SetFact) and op.fact.field in {"brand", "model"}:
        # A normalized model label is not a literal citation. Do not admit it as a fact;
        # a vehicle-linked send still needs its own current, grounded vehicle selection.
        return op.modality == "question" or (
            op.modality == "asserted" and str(op.fact.value) not in op.evidence
        )
    if _message_request(op):
        return op.modality == "question"
    if isinstance(op, RecordEvent) and op.event.kind in {"general_inquiry", "unanswered_question"}:
        refs = (op.event.opportunity_id, op.event.vehicle_id)
        return op.modality == "question" and any(
            isinstance(ref, LocalReference)
            and isinstance(
                declaration := rejected.get(ref.local), (CreateOpportunity, CreateVehicle)
            )
            and declaration.modality == "question"
            for ref in refs
        )
    return False


def safe_for_automatic_review(
    output: Proposals, receipt: Review, catalog: ReferenceCatalog, history: dict[str, Bound]
) -> bool:
    if not receipt.issues:
        return True
    if output.issues or set(receipt.issues) - {
        "unsupported_classification",
        "invalid_evidence_or_reference",
    }:
        return False
    rejected = {
        op.operation_id: op for op in output.operations if op.operation_id not in receipt.keys
    }
    if not rejected or not all(
        _is_bookkeeping_rejection(op, rejected, history) for op in rejected.values()
    ):
        return False
    # Recheck exact source parts, spans and ownership for all proposals, including
    # local entities that were discarded by the sales projection. This does not
    # admit any of those proposals into the ledger.
    try:
        CustomerIntelligenceV2(
            schema_version="2", operations=list(output.operations)
        ).operation_keys(catalog)
    except (ValueError, KeyError, OverflowError):
        return False
    return True
