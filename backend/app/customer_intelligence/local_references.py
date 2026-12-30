"""Canonicalize only typed, exact references to already verified local declarations."""

from collections.abc import Mapping
from dataclasses import dataclass
from string import hexdigits
from uuid import UUID

from app.customer_intelligence.schemas import (
    ComparisonEvent,
    CorrectEvent,
    CorrectFact,
    CreateOpportunity,
    CreateVehicle,
    LocalReference,
    NewQuotation,
    Operation,
    QuotationEvent,
    QuotationRequest,
    RecordEvent,
    ReferenceCatalog,
    SetFact,
)


@dataclass(frozen=True)
class Normalization:
    operation_id: str
    path: str
    alias: str


def _reserved(alias: str, catalog: ReferenceCatalog) -> bool:
    # Never reinterpret opaque ledger keys (even stale ones), inbox or catalog UUIDs.
    if len(alias) == 64 and all(char in hexdigits for char in alias):
        return True
    try:
        UUID(alias)
    except ValueError:
        pass
    else:
        return True
    return (
        alias in catalog.prior_operations
        or alias in catalog.opportunity_ids
        or alias in catalog.vehicle_owners
        or alias in catalog.quotation_owners
        or alias == catalog.conversation_id
        or any(
            alias == source.source_message_id
            for source in (*catalog.new_sources, *catalog.background_sources)
        )
    )


def normalize_local_references(
    op: Operation, declarations: Mapping[str, Operation], catalog: ReferenceCatalog
) -> tuple[Operation, tuple[Normalization, ...]]:
    """Stage a copy. The caller must bind the entire dependency closure before using it."""
    if isinstance(op, CreateVehicle):
        container, payload = "", op
    elif isinstance(op, (SetFact, CorrectFact)):
        container, payload = "fact", op.fact
    elif isinstance(op, (RecordEvent, CorrectEvent)):
        container, payload = "event", op.event
    else:
        return op, ()

    changes = []

    def local(value, path: str, kind: type):
        if not isinstance(value, str) or value not in declarations or _reserved(value, catalog):
            return value
        declaration = declarations[value]
        if not isinstance(declaration, kind):
            return value
        if kind is RecordEvent and not (
            isinstance(declaration.event, QuotationRequest)
            and isinstance(declaration.event.quotation_id, NewQuotation)
        ):
            return value
        field = f"{container}.{path}" if container else path
        changes.append(Normalization(op.operation_id, field, value))
        return LocalReference(local=value)

    updates = {}
    for field, kind in (("opportunity_id", CreateOpportunity), ("vehicle_id", CreateVehicle)):
        if hasattr(payload, field):
            updates[field] = local(getattr(payload, field), field, kind)
    if isinstance(payload, ComparisonEvent):
        updates["vehicle_ids"] = [
            local(ref, f"vehicle_ids[{index}]", CreateVehicle)
            for index, ref in enumerate(payload.vehicle_ids)
        ]
    if isinstance(payload, QuotationEvent):
        updates["quotation_id"] = local(payload.quotation_id, "quotation_id", RecordEvent)
    if not changes:
        return op, ()
    updated = payload.model_copy(update=updates)
    return (op.model_copy(update={container: updated}) if container else updated), tuple(changes)
