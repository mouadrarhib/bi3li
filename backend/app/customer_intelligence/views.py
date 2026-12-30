"""Read-only V2 handles for extraction and a JSON view of the reloaded projection."""

from datetime import UTC, datetime
from uuid import UUID

from app.customer_intelligence.contract import proposed_catalog_id
from app.customer_intelligence.decisions import customer_summary, lead_score
from app.customer_intelligence.evidence import Bound
from app.customer_intelligence.state import CustomerState, ManualCity


def vehicle_context(state: CustomerState) -> dict[str, object]:
    """Compact, dated vehicle evidence for on-demand sales assistance."""
    fields = {"brand", "model", "trim", "fuel_type", "transmission"}
    vehicles = []
    for vehicle in state.vehicles.values():
        facts = {
            name: item
            for name, item in vehicle.items()
            if name in fields and state.is_current(item)
        }
        if facts:
            values = {name: item.value for name, item in facts.items()}
            model = facts.get("model")
            if model and (vehicle_id := proposed_catalog_id(model.operation)) is not None:
                values["catalog_vehicle_id"] = str(vehicle_id)
            latest = max(
                (item.inbox.timestamp for item in facts.values() if item.inbox is not None),
                default=None,
            )
            if latest is not None:
                values["as_of"] = latest.astimezone(UTC).isoformat(timespec="seconds")
            vehicles.append((latest or datetime.min.replace(tzinfo=UTC), values))
    vehicles.sort(key=lambda entry: entry[0])
    return {
        "vehicles_of_interest": [values for _, values in vehicles[-8:]],
        "recent_signal_types": list(dict.fromkeys(item.kind for item in state.active_signals[-8:])),
    }


def catalog_ids_for_message(state: CustomerState, message_id: UUID) -> frozenset[UUID]:
    return frozenset(
        vehicle_id
        for fields in state.vehicles.values()
        if (item := fields.get("model")) is not None
        and item.inbox is not None
        and item.inbox.message_id == message_id
        and state.is_current(item)
        and (vehicle_id := proposed_catalog_id(item.operation)) is not None
    )


def catalog_exclusions_for_message(state: CustomerState, message_id: UUID) -> frozenset[UUID]:
    """Keep an explicit, vehicle-scoped rejection distinct from an ambiguous mention."""
    return frozenset(
        vehicle_id
        for event in state.events.values()
        if event.kind == "no_longer_interested"
        and event.inbox is not None
        and event.inbox.message_id == message_id
        and event.vehicle_id is not None
        and (model := state.vehicles.get(event.vehicle_id, {}).get("model")) is not None
        and (vehicle_id := proposed_catalog_id(model.operation)) is not None
    )


def _reference(item: Bound) -> dict:
    # A previous completion's local aliases are meaningless in the next one.
    data = item.operation.model_dump(
        mode="json",
        exclude_none=True,
        exclude={"operation_id", "context_sources", "confidence_score", "evidence_start"},
    )
    payload = data.get("fact") or data.get("event") or data
    if item.field or item.kind:
        del data["evidence"]
    for name in ("opportunity_id", "vehicle_id", "quotation_id"):
        if name in payload:
            payload[name] = getattr(item, name)
    if item.compared:
        payload["vehicle_ids"] = list(item.compared)
    return data


def reference_catalog(state: CustomerState) -> dict:
    """Provide current facts, events and revision handles from the chronological prefix."""
    current = set(state.events)
    for fields in (state.profile, *state.opportunities.values(), *state.vehicles.values()):
        current.update(item.key for item in fields.values() if isinstance(item, Bound))
    for quote in state.quotations.values():
        current.add((quote.resolution or quote.request).key)
    return {
        "opportunity_ids": sorted(state.opportunities),
        "vehicle_owners": state.vehicle_owners,
        "quotation_owners": {
            key: {
                "opportunity_id": quote.request.opportunity_id,
                "vehicle_id": quote.request.vehicle_id,
                "status": quote.status,
            }
            for key, quote in state.quotations.items()
        },
        "prior_operations": {
            key: _reference(item)
            for key, item in state.history.items()
            if key in current or not (item.field or item.kind)
        },
    }


def _fact(item: Bound | ManualCity) -> dict:
    if isinstance(item, ManualCity):
        return {"manual": True, "value": item.value}
    return {"operation_key": item.key, "value": item.value}


def persisted_state(state: CustomerState) -> dict:
    """Keep accepted evidence distinct from current values, conflicts and derived decisions."""
    return {
        "profile": {name: _fact(item) for name, item in state.profile.items()},
        "opportunities": {
            key: {name: _fact(item) for name, item in fields.items()}
            for key, fields in state.opportunities.items()
        },
        "vehicles": {
            key: {name: _fact(item) for name, item in fields.items()}
            for key, fields in state.vehicles.items()
        },
        "vehicle_owners": state.vehicle_owners,
        "quotations": {
            key: {
                "status": quote.status,
                "request": quote.request.key,
                "resolution": quote.resolution.key if quote.resolution else None,
            }
            for key, quote in state.quotations.items()
        },
        "events": list(state.events),
        "directives": {name: item.key for name, item in state.directives.items()},
        "conflicts": [item.key for item in state.conflicts],
        "history": {
            key: {
                "operation": item.operation.model_dump(mode="json", exclude_none=True),
                "opportunity_id": item.opportunity_id,
                "vehicle_id": item.vehicle_id,
                "quotation_id": item.quotation_id,
                "compared": list(item.compared),
            }
            for key, item in state.history.items()
        },
        "calls_allowed": state.calls_allowed,
        "active_signals": [item.key for item in state.active_signals],
        "drafts": sorted(state.drafts),
        "lead_score": lead_score(state),
        "summary": customer_summary(state),
    }
