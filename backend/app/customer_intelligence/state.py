"""In-memory projection of bound V2 operations, in conversation order."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from app.customer_intelligence.evidence import (
    CONTACT,
    FUNDING,
    TIMELINE,
    Bound,
    Review,
    denies_contact,
)
from app.customer_intelligence.schemas import (
    ClearFact,
    ComparisonEvent,
    CorrectEvent,
    CorrectFact,
    CreateOpportunity,
    CreateVehicle,
    Message,
    Name,
    NewQuotation,
    OpportunityEvent,
    QuotationOwner,
    ReferenceCatalog,
    ResolveEvent,
    Retract,
    Source,
    creation_order,
)


@dataclass(frozen=True)
class ManualCity:
    value: str | None
    created_at: datetime | None = field(default=None, compare=False, repr=False)
    request_id: UUID | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        TypeAdapter(Name | None).validate_python(self.value)


@dataclass
class Quotation:
    request: Bound
    status: Literal["open", "withdrawn", "fulfilled"] = "open"
    resolution: Bound | None = None


_EXCLUSIVE = (FUNDING, TIMELINE, {"ready_to_purchase", "deferred"})
_REQUESTS = {
    "test_drive_request": "test_drive",
    "showroom_visit_request": "showroom_visit",
    "financing_discussion_request": "financing_discussion",
}


def _earlier_consent(item: Bound, other: Bound) -> bool:
    """Use inbox time, preferring refusal on ties. Offline inputs are already ordered."""
    if not item.inbox or not other.inbox:
        return False
    return (item.inbox.timestamp, denies_contact(item), item.inbox.message_id) < (
        other.inbox.timestamp,
        denies_contact(other),
        other.inbox.message_id,
    )


def _can_resolve(prior: Bound, op: ResolveEvent) -> bool:
    if prior.kind == "unanswered_question":
        return op.subject == "salesperson" and op.resolution == "answered"
    if prior.kind == "missing_information":
        return op.resolution in {"answered", "fulfilled"}
    if prior.kind == "salesperson_commitment":
        return op.subject == "salesperson" and op.resolution in {
            "fulfilled",
            "completed",
            "cancelled",
        }
    if prior.kind in {"appointment_proposed", "agreed_appointment"}:
        return op.resolution in {"completed", "cancelled", "declined", "withdrawn"}
    if prior.kind in _REQUESTS or prior.kind == "action_requested":
        if op.subject == "salesperson":
            return op.resolution in {"completed", "fulfilled", "declined"}
        return op.resolution in {"cancelled", "withdrawn"}
    return False


@dataclass
class CustomerState:
    profile: dict[str, Bound | ManualCity] = field(default_factory=dict)
    opportunities: dict[str, dict[str, Bound]] = field(default_factory=dict)
    vehicles: dict[str, dict[str, Bound]] = field(default_factory=dict)
    vehicle_owners: dict[str, str] = field(default_factory=dict)
    quotations: dict[str, Quotation] = field(default_factory=dict)
    conflicts: list[Bound] = field(default_factory=list)
    events: dict[str, Bound] = field(default_factory=dict)
    directives: dict[str, Bound] = field(default_factory=dict)
    history: dict[str, Bound] = field(default_factory=dict)

    @property
    def city(self) -> Bound | ManualCity | None:
        return self.profile.get("city")

    @property
    def signals(self) -> list[Bound]:
        return [
            e
            for e in self.events.values()
            if isinstance(e.operation.event, (OpportunityEvent, ComparisonEvent))
        ]

    @property
    def active_signals(self) -> list[Bound]:
        active = {item.key for item in self.signals}
        active.update(q.request.key for q in self.quotations.values() if q.status == "open")
        return [
            item for key, item in self.history.items() if key in active and self.is_current(item)
        ]

    def is_current(self, item: Bound) -> bool:
        """A loss ends prior commercial activity only within the stated scope."""
        for key, event in reversed(self.history.items()):
            if key == item.key:
                return True
            if (
                key in self.events
                and event.kind == "no_longer_interested"
                and event.opportunity_id == item.opportunity_id
                and (event.vehicle_id is None or event.vehicle_id == item.vehicle_id)
            ):
                return False
        return False

    def permission(self, action: str) -> bool | None:
        directive = self.directives.get(action) or self.directives.get("all")
        if not directive:
            return None
        if directive.kind == "contact_directive":
            return directive.operation.event.allowed
        return directive.kind == "call_requested"

    @property
    def calls_allowed(self) -> bool | None:
        return self.permission("call")

    @property
    def drafts(self) -> set[str]:
        actions = set()
        if "call" in self.directives and self.directives["call"].kind == "call_requested":
            actions.add("call")
        if any(q.status == "open" and self.is_current(q.request) for q in self.quotations.values()):
            actions.add("quotation")
        for item in self.events.values():
            if not self.is_current(item):
                continue
            if item.kind in _REQUESTS:
                actions.add(_REQUESTS[item.kind])
            elif item.kind == "action_requested":
                actions.add(item.operation.event.action)
        return {action for action in actions if self.permission(action) is not False}

    def catalog(
        self, conversation_id: str, message: Message, history: list[Message]
    ) -> ReferenceCatalog:
        return ReferenceCatalog(
            conversation_id=conversation_id,
            new_sources=[message],
            background_sources=[
                Source(
                    source_message_id=m.source_message_id,
                    source_part=m.source_part,
                    revision=m.revision,
                )
                for m in history
            ],
            opportunity_ids=frozenset(self.opportunities),
            vehicle_owners=self.vehicle_owners,
            quotation_owners={
                key: QuotationOwner(
                    opportunity_id=q.request.opportunity_id, vehicle_id=q.request.vehicle_id
                )
                for key, q in self.quotations.items()
            },
            prior_operations={
                key: "fact" if entry.field else "event" if entry.kind else "entity"
                for key, entry in self.history.items()
            },
        )

    def _fields(self, item: Bound):
        if item.vehicle_id:
            return self.vehicles[item.vehicle_id]
        if item.opportunity_id:
            return self.opportunities[item.opportunity_id]
        return self.profile

    def _current_event(self, prior: Bound) -> bool:
        if not prior.quotation_id:
            return prior.key in self.events
        quote = self.quotations.get(prior.quotation_id)
        return bool(quote and (quote.resolution or quote.request) == prior)

    def _valid_revision(self, item: Bound) -> bool:
        op = item.operation
        prior = self.history.get(op.target_operation_id)
        if not prior:
            return False
        if isinstance(op, ResolveEvent):
            return prior.key in self.events and _can_resolve(prior, op)
        if prior.operation.subject != op.subject:
            return False
        if prior.kind in CONTACT and _earlier_consent(item, prior):
            return False
        if prior.field:
            current = self._fields(prior).get(prior.field)
            if isinstance(op, CorrectFact):
                return (prior.field, prior.scope) == (item.field, item.scope) and (
                    current == prior or isinstance(current, ManualCity)
                )
            return isinstance(op, (ClearFact, Retract)) and current == prior
        if isinstance(op, CorrectEvent):
            if not self._current_event(prior) or prior.scope != item.scope:
                return False
            if (
                prior.quotation_id
                and item.quotation_id
                and (prior.quotation_id != item.quotation_id or prior.kind != item.kind)
            ):
                return False
            if prior.kind in CONTACT:
                return item.kind in CONTACT and getattr(
                    prior.operation.event, "action", "call"
                ) == getattr(op.event, "action", "call")
            return item.kind not in CONTACT
        return isinstance(op, Retract) and (not prior.kind or self._current_event(prior))

    def target_is_current(self, item: Bound) -> bool:
        if isinstance(
            item.operation, (CorrectFact, ClearFact, CorrectEvent, ResolveEvent, Retract)
        ):
            return self._valid_revision(item)
        if item.kind in {"quotation_delivered", "quotation_withdrawn"}:
            quote = self.quotations.get(item.quotation_id)
            return quote is not None and quote.status == "open"
        return True

    def permits(self, item: Bound, *, other_limit: Bound | None = None) -> bool:
        """Check mutable business preconditions against the state preceding this operation."""
        op = item.operation
        if isinstance(op, CreateOpportunity):
            return item.key not in self.opportunities
        if item.opportunity_id and item.opportunity_id not in self.opportunities:
            return False
        if isinstance(op, CreateVehicle):
            return item.key not in self.vehicles
        if item.vehicle_id and self.vehicle_owners.get(item.vehicle_id) != item.opportunity_id:
            return False
        if any(self.vehicle_owners.get(v) != item.opportunity_id for v in item.compared):
            return False
        if isinstance(
            op, (CorrectFact, ClearFact, CorrectEvent, ResolveEvent, Retract)
        ) and not self._valid_revision(item):
            return False
        if item.quotation_id:
            if isinstance(op.event.quotation_id, NewQuotation):
                return item.quotation_id not in self.quotations
            quote = self.quotations.get(item.quotation_id)
            if not quote or quote.request.scope != item.scope:
                return False
            if isinstance(op, CorrectEvent) and quote.resolution:
                return quote.resolution.key == op.target_operation_id
            return quote.status == "open"
        if item.field in {"budget_min", "budget_max"}:
            lower = item.field == "budget_min"
            other = self._fields(item).get("budget_max" if lower else "budget_min")
            # A set cannot overwrite a conflicting existing value. Check the
            # effective endpoint, not a proposed value that would only be a conflict.
            if other_limit and (other is None or isinstance(other_limit.operation, CorrectFact)):
                other = other_limit
            if other:
                low, high = (item, other) if lower else (other, item)
                return Decimal(low.value) <= Decimal(high.value)
        return True

    def _apply_fact(self, item: Bound) -> None:
        fields = self._fields(item)
        current = fields.get(item.field)
        if current is None:
            fields[item.field] = item
            return
        same = current.value == item.value
        if item.field in {"budget_min", "budget_max", "monthly_payment", "down_payment"}:
            same = Decimal(current.value) == Decimal(item.value)
        if not isinstance(current, ManualCity) and (
            same or isinstance(item.operation, CorrectFact)
        ):
            fields[item.field] = item
        elif not same:
            self.conflicts.append(item)

    def _apply_event(self, item: Bound) -> None:
        event = item.operation.event
        if isinstance(item.operation, CorrectEvent):
            prior = self.history[item.operation.target_operation_id]
            self.events.pop(prior.key, None)
            if prior.quotation_id:
                quote = self.quotations[prior.quotation_id]
                if quote.resolution:
                    quote.resolution = None
                    quote.status = "open"
                else:
                    del self.quotations[prior.quotation_id]
        if item.quotation_id:
            if item.kind == "quotation_request":
                self.quotations.setdefault(item.quotation_id, Quotation(item))
            else:
                quote = self.quotations[item.quotation_id]
                quote.status = "fulfilled" if item.kind == "quotation_delivered" else "withdrawn"
                quote.resolution = item
            return
        if item.kind in CONTACT:
            action = getattr(event, "action", "call")
            current = self.directives.get(action) or self.directives.get("all")
            if current and _earlier_consent(item, current):
                return
            if action == "all":
                # A late global directive still applies to channels with no newer decision.
                self.directives = {
                    key: value
                    for key, value in self.directives.items()
                    if _earlier_consent(item, value)
                }
            self.directives[action] = item
            self.events = {
                k: v
                for k, v in self.events.items()
                if v.kind not in CONTACT or v in self.directives.values()
            }
        for group in _EXCLUSIVE:
            if item.kind in group:
                self.events = {
                    k: v
                    for k, v in self.events.items()
                    if v.scope != item.scope or v.kind not in group
                }
        self.events[item.key] = item

    def apply(self, item: Bound) -> None:
        op = item.operation
        if isinstance(op, CreateOpportunity):
            self.opportunities[item.key] = {}
        elif isinstance(op, CreateVehicle):
            self.vehicles[item.key] = {}
            self.vehicle_owners[item.key] = item.opportunity_id
        elif isinstance(op, ClearFact):
            prior = self.history[op.target_operation_id]
            fields = self._fields(prior)
            if fields.get(prior.field) == prior:
                del fields[prior.field]
        elif isinstance(op, ResolveEvent):
            self.events.pop(op.target_operation_id, None)
        elif item.field:
            self._apply_fact(item)
        elif item.kind:
            self._apply_event(item)
        self.history[item.key] = item


def _transition_order(item: Bound) -> tuple[int, str, str]:
    """Undo/clear first, then declarations, directives and scoped commercial activity."""
    op = item.operation
    if isinstance(op, Retract):
        phase = -2
    elif isinstance(op, ClearFact):
        phase = -1
    elif creation_order(op) < 3:
        phase = creation_order(op)
    elif item.kind == "contact_directive":
        phase = 3 if op.event.action == "all" else 4
    elif item.kind == "no_longer_interested":
        phase = 7  # Ends earlier activity in its scope, including same-message drafts.
    elif isinstance(getattr(op, "event", None), OpportunityEvent) and item.kind not in FUNDING:
        phase = 5
    else:
        phase = 6
    return phase, item.field or item.kind or "", item.key


def _changes(items: Sequence[Bound]) -> Iterator[tuple[Bound, ...]]:
    """Treat all writes to a scoped range as one transition, including mixed sets/edits."""
    bounds = {
        (item.scope, item.field): item
        for item in items
        if item.field in {"budget_min", "budget_max"}
    }
    for item in items:
        if (item.scope, item.field) in bounds:
            low = bounds.get((item.scope, "budget_min"))
            high = bounds.get((item.scope, "budget_max"))
            if low and high:
                if item == low:
                    yield low, high
                continue
        yield (item,)


def _permitted(state: CustomerState, change: tuple[Bound, ...]) -> bool:
    if len(change) == 1:
        return state.permits(change[0])
    low, high = change
    # Validate both targets before either field changes. Single-bound updates still
    # have to respect the other committed bound.
    return state.permits(low, other_limit=high) and state.permits(high, other_limit=low)


def project(records: Sequence[Review | ManualCity]) -> CustomerState:
    """Apply corrections in source order and undo only explicitly retracted evidence."""
    removed = set()
    for record in reversed(records):
        if isinstance(record, Review):
            for item in record.operations:
                if item.key not in removed and isinstance(item.operation, Retract):
                    removed.add(item.operation.target_operation_id)
    state = CustomerState()
    for record in records:
        if isinstance(record, ManualCity):
            state.profile["city"] = record
            continue
        active = [item for item in record.operations if item.key not in removed]
        for change in _changes(active):
            if isinstance(change[0].operation, Retract) or _permitted(state, change):
                for item in change:
                    state.apply(item)
    return state


def _prune_orphans(items: list[Bound], referenced: frozenset[str]) -> tuple[Bound, ...]:
    """Don't leave empty parents behind when all of their proposed children failed."""
    used = set()
    kept = []
    for item in reversed(items):
        declaration = isinstance(item.operation, (CreateOpportunity, CreateVehicle))
        if declaration and item.operation.operation_id in referenced and item.key not in used:
            continue
        used.update((*item.scope, *item.compared))
        kept.append(item)
    return tuple(reversed(kept))


def admit(
    records: Sequence[Review | ManualCity],
    state: CustomerState,
    review: Review,
    referenced: frozenset[str],
    *,
    current: CustomerState | None = None,
) -> Review:
    """Check business preconditions on a temporary projection, before recording any changes."""
    accepted = []
    issues = list(review.issues)
    ordered = sorted(review.operations, key=_transition_order)
    # Retractions in the same receipt all target the pre-message snapshot.
    # One undo must not make a previously stale sibling suddenly admissible.
    updates = []
    for item in ordered:
        if not isinstance(item.operation, Retract):
            updates.append(item)
        elif state.permits(item) and (current is None or current.target_is_current(item)):
            accepted.append(item)
        else:
            issues.append("invalid_transition")
    if accepted:
        state = project([*records, Review(review.message, tuple(accepted), ())])
    for change in _changes(updates):
        if not _permitted(state, change) or (
            current is not None and not all(current.target_is_current(item) for item in change)
        ):
            issues.append("invalid_transition")
            continue
        accepted.extend(change)
        for item in change:
            state.apply(item)
    return Review(review.message, _prune_orphans(accepted, referenced), tuple(issues))
