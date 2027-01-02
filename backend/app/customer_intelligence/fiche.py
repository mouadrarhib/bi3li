"""Build the public dossier from a single conversation's verified ledger projection."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.customer_intelligence import queries
from app.customer_intelligence.city_review import review_city
from app.customer_intelligence.evidence import Bound, Review
from app.customer_intelligence.fiche_schemas import (
    ClientFiche,
    EditFicheField,
    EvidenceMode,
    FicheChange,
    FicheContact,
    FicheEvent,
    FicheEventDetails,
    FicheEvidence,
    FicheFact,
    FicheField,
    FicheFieldHistory,
    FicheObservation,
    FicheOpportunity,
    FicheOwner,
    FicheQuotation,
    FicheVehicle,
    FieldValue,
    InformationStatus,
    ManualChange,
)
from app.customer_intelligence.manual import (
    BUDGET_FIELDS,
    FOLLOW_UP_FIELDS,
    InvalidFieldEdit,
    ManualEdit,
    ManualSalesEdit,
    StaleFiche,
    manual_value,
)
from app.customer_intelligence.outcomes import processing_outcome
from app.customer_intelligence.persistence import FicheSnapshot, PersistentConversationAnalysis
from app.customer_intelligence.sales import (
    actionable_quotations,
    build_assistance,
    closed_stage,
    sales_records,
    validate_sales_change,
)
from app.customer_intelligence.sales_schemas import (
    ManualSalesChange,
    SalesRecord,
    SavedSalesEntry,
    SaveSalesEntry,
)
from app.customer_intelligence.schemas import (
    CorrectEvent,
    CorrectFact,
    MoneyFact,
    RecordEvent,
    Retract,
    ScopedPurchaseFact,
    SetFact,
    VehicleNameFact,
)
from app.customer_intelligence.state import ManualCity

PROFILE_FIELDS = (
    "first_name", "last_name", "city", "profession", "company_name", "neighborhood",
    "customer_type", "preferred_language", "preferred_contact_time", "current_vehicle", "notes",
    "email", "bank_relationship", "bank_account_activity",
)
OPPORTUNITY_FIELDS = (
    "purchase_timeline", "purchase_motivation", "decision_maker",
    "has_trade_in", "sales_stage", "reported_sales_stage",
)
VEHICLE_FIELDS = (
    "model", "trim", "brand", "color", "desired_options", "is_competitor", "interest_level",
    "transmission", "fuel_type",
)
FINANCING_FIELDS = (
    "payment_method", "budget_min", "budget_max", "down_payment", "monthly_payment",
    "financing_duration", "financing_application_status", "lender_decision",
)
SCOPED_FIELDS = (
    "quantity", "intended_usage", "eligibility_support", "financing_eligibility",
    "customer_reported_progress", "salesperson_reported_progress",
)
QUALIFICATION = {
    "ready_to_purchase", "deferred", "within_7_days", "within_30_days", "within_90_days",
    "over_90_days", "financing_approved", "financing_blocked", "funds_available",
    "financing_inquiry", "financing", "budget", "buying_signal", "objection", "requirement",
    "insight",
}
SALES_PROGRESS = {
    "general_inquiry", "pricing_request", "test_drive_request", "negotiation",
    "no_longer_interested", "engaged", "showroom_visit_request", "financing_discussion_request",
    "vehicle_comparison", "vehicle_preference", "appointment_proposed", "agreed_appointment",
}
FOLLOW_UP = {
    "call_requested", "call_refused", "contact_directive", "action_requested",
    "salesperson_commitment", "missing_information",
}


def _mode(item: Bound) -> EvidenceMode:
    if item.operation.basis == "inferred":
        return "inferred"
    if item.operation.modality in ("question", "planned"):
        return item.operation.modality
    return "explicit"


def _evidence(item: Bound) -> FicheEvidence:
    if item.inbox is None:
        raise ValueError("Stored intelligence has no inbox source.")
    op = item.operation
    return FicheEvidence(
        message_id=item.inbox.message_id,
        part=op.source_part,
        revision=op.revision,
        excerpt=op.evidence,
        timestamp=item.inbox.timestamp,
        speaker=op.subject,
        mode=_mode(item),
        excerpt_start=getattr(op, "evidence_start", None),
    )


def _fact(item: Bound) -> FicheFact:
    op = item.operation
    if not isinstance(op, (SetFact, CorrectFact)):
        raise TypeError("Expected a fact observation.")
    return FicheFact(
        document_type=op.fact.document_type if isinstance(op.fact, ScopedPurchaseFact) else None,
        document_status=op.fact.document_status if isinstance(op.fact, ScopedPurchaseFact) else None,
        field="reported_sales_stage" if op.fact.field == "sales_stage" else op.fact.field,
        value=op.fact.value,
        currency=op.fact.currency if isinstance(op.fact, MoneyFact) else None,
        catalog_vehicle_id=(
            op.fact.catalog_vehicle_id if isinstance(op.fact, VehicleNameFact) else None
        ),
    )


def _event_details(item: Bound) -> FicheEventDetails:
    op = item.operation
    if not isinstance(op, (RecordEvent, CorrectEvent)):
        raise TypeError("Expected an event observation.")
    event = op.event
    return FicheEventDetails(
        kind=event.kind,
        content=getattr(event, "content", None),
        category=getattr(event, "category", None),
        action=getattr(event, "action", None) or getattr(event, "appointment_action", None),
        allowed=getattr(event, "allowed", None),
        suggested_at=getattr(event, "suggested_at", None),
        appointment_at=getattr(event, "appointment_at", None),
        quotation_id=item.quotation_id,
        compared_vehicle_ids=list(item.compared),
    )


def _field_id(owner: FicheOwner, field: str) -> str:
    return f"{owner.kind}:{owner.id}:{field}"


def _audit_value(field: FicheField) -> FieldValue:
    return FieldValue(
        value=field.value, currency=field.currency, observation_id=field.observation_id
    )


def _differs(left: FieldValue, right: Bound) -> bool:
    if left.value is not None and left.currency:
        return Decimal(left.value) != Decimal(right.value)
    return left.value != right.value


def _invalid_range(low: int | str | None, high: int | str | None) -> bool:
    return low is not None and high is not None and Decimal(low) > Decimal(high)


class _FicheProjection:
    def __init__(self, conversation_id: UUID, snapshot: FicheSnapshot) -> None:
        self.owner = FicheOwner(kind="conversation", id=str(conversation_id))
        self.snapshot = snapshot
        self.state = state = snapshot.state
        self.city_review = review_city(snapshot)
        self.overrides: dict[str, ManualEdit | ManualCity] = {}
        for record in snapshot.records:
            if isinstance(record, ManualCity):
                self.overrides[_field_id(self.owner, "city")] = record
            elif isinstance(record, ManualEdit) and record.change.action != "reject_city":
                key = _field_id(record.change.owner, record.change.field)
                if record.change.action == "unlock":
                    self.overrides.pop(key, None)
                else:
                    self.overrides[key] = record
        self.current = {
            key for key, item in state.events.items() if state.is_current(item)
        }
        for quote in state.quotations.values():
            for item in (quote.request, quote.resolution):
                if item is not None and state.is_current(item):
                    self.current.add(item.key)
        self.current.update(state.opportunities)
        self.current.update(
            key for key in state.vehicles if state.is_current(state.history[key])
        )
        self.order = {key: index for index, key in enumerate(state.history)}
        self.retractions = {
            item.operation.target_operation_id: key
            for key, item in state.history.items()
            if isinstance(item.operation, Retract)
        }
        self.conflicts: dict[tuple[str | None, str | None, str | None], list[Bound]] = defaultdict(
            list
        )
        for conflict in state.conflicts:
            self.conflicts[(*conflict.scope, conflict.field)].append(conflict)
        self.disputed: set[str] = set(self.city_review.proposals)
        if self.city_review.established:
            self.current.add(self.city_review.established.key)
        owners = [self._owner(state.history[key]) for key in (*state.opportunities, *state.vehicles)]
        self.owners = {(owner.kind, owner.id): owner for owner in (self.owner, *owners)}

    def _owner(self, item: Bound) -> FicheOwner:
        if item.operation.operation == "create_vehicle":
            return FicheOwner(kind="vehicle", id=item.key, opportunity_id=item.opportunity_id)
        if item.operation.operation == "create_opportunity":
            return FicheOwner(kind="opportunity", id=item.key)
        if item.vehicle_id:
            return FicheOwner(kind="vehicle", id=item.vehicle_id, opportunity_id=item.opportunity_id)
        if item.opportunity_id:
            return FicheOwner(kind="opportunity", id=item.opportunity_id)
        return self.owner

    def _event(self, item: Bound) -> FicheEvent:
        return FicheEvent(
            **_event_details(item).model_dump(),
            id=item.key, owner=self._owner(item), evidence=_evidence(item),
        )

    def _city_field(self, *, overlay: bool = True) -> FicheField:
        established = self.city_review.established
        pending = list(self.city_review.proposals)
        key = _field_id(self.owner, "city")
        field = FicheField(
            id=key, owner=self.owner, field="city", editable=True,
            status="disputed" if pending else _mode(established) if established else "unknown",
            value=established.value if established else None,
            observation_id=established.key if established else None,
            evidence=_evidence(established) if established else None,
            conflicting_observation_ids=pending,
        )
        edit = self.overrides.get(key) if overlay else None
        if edit is None:
            return field
        if isinstance(edit, ManualCity):
            value = FieldValue(value=edit.value, observation_id=str(edit.request_id))
            timestamp = edit.created_at
        else:
            value, timestamp = edit.change.result, edit.timestamp
        raw = self.state.profile.get("city")
        source = raw if isinstance(raw, Bound) and raw.key in pending else established
        intelligence = FicheObservation(
            **_fact(source).model_dump(), status="disputed" if source.key in pending else _mode(source),
            observation_id=source.key, evidence=_evidence(source),
        ) if source else None
        return FicheField(
            id=key, owner=self.owner, field="city", editable=True, locked=True,
            status="manual_override", **value.model_dump(), recorded_at=timestamp,
            conflicting_observation_ids=pending, intelligence=intelligence,
        )

    def _field(
        self, owner: FicheOwner, name: str, item: Bound | None, *, overlay: bool = True
    ) -> FicheField:
        if name == "city":
            return self._city_field(overlay=overlay)
        key = _field_id(owner, name)
        field = FicheField(
            id=key, field=name, owner=owner, status="unknown",
            editable=name not in {
                "email", "reported_sales_stage",
                "customer_reported_progress", "salesperson_reported_progress",
            },
        )
        candidates = []
        if item is not None:
            observation = _fact(item)
            status: InformationStatus = "historical"
            if self.state.is_current(item):
                self.current.add(item.key)
                status = _mode(item)
                candidates = [
                    candidate
                    for candidate in self.conflicts[(*item.scope, item.field)]
                    if self.order[candidate.key] > self.order[item.key]
                    and self.state.is_current(candidate)
                ]
                if candidates:
                    status = "disputed"
                    self.disputed.update(candidate.key for candidate in candidates)
                    self.disputed.add(item.key)
            field = field.model_copy(update={
                **observation.model_dump(), "status": status, "observation_id": item.key,
                "evidence": _evidence(item),
                "conflicting_observation_ids": [candidate.key for candidate in candidates],
            })

        edit = self.overrides.get(key) if overlay else None
        if edit is None:
            return field
        if isinstance(edit, ManualCity):
            value = FieldValue(value=edit.value, observation_id=str(edit.request_id))
            timestamp = edit.created_at
        else:
            value, timestamp = edit.change.result, edit.timestamp
        if item is not None and field.status != "historical":
            candidates.insert(0, item)
        conflicts = [
            candidate.key for candidate in candidates
            if candidate.inbox and timestamp and candidate.inbox.timestamp >= timestamp
            and _differs(value, candidate)
        ]
        self.disputed.update(conflicts)
        return FicheField(
            id=key, field=name, owner=owner, status="manual_override", editable=True, locked=True,
            **value.model_dump(), recorded_at=timestamp, conflicting_observation_ids=conflicts,
            intelligence=FicheObservation.model_validate(field.model_dump()),
            verification_reference=(
                edit.change.verification_reference if isinstance(edit, ManualEdit) else None
            ),
        )

    def _display_fact(self, values: dict, name: str) -> Bound | None:
        if name == "sales_stage":
            return None  # The V2 field by this name is a customer report, never CRM authority.
        return values.get("sales_stage" if name == "reported_sales_stage" else name)

    def _fields(self, owner: FicheOwner, values: dict, names: tuple[str, ...]) -> list[FicheField]:
        return [self._field(owner, name, self._display_fact(values, name)) for name in names]

    def _financing(self, owner: FicheOwner, values: dict) -> list[FicheField]:
        fields = self._fields(owner, values, FINANCING_FIELDS)
        limits = [field for field in fields if field.field in BUDGET_FIELDS]
        if _invalid_range(*(field.value for field in limits)):
            for field in limits:
                field.budget_range_conflict = True
        return fields

    def field(self, field_id: str, *, overlay: bool = True) -> FicheField | None:
        parts = field_id.split(":")
        if len(parts) != 3:
            return None
        kind, key, name = parts
        owner = self.owners.get((kind, key))
        if owner is None:
            return None
        if kind == "conversation":
            values, names = self.state.profile, PROFILE_FIELDS
        elif kind == "opportunity":
            values = self.state.opportunities[key]
            names = OPPORTUNITY_FIELDS + FINANCING_FIELDS + SCOPED_FIELDS
        else:
            values = self.state.vehicles[key]
            names = VEHICLE_FIELDS + FINANCING_FIELDS + SCOPED_FIELDS
        if name not in (*names, *FOLLOW_UP_FIELDS):
            return None
        if overlay and name in BUDGET_FIELDS:
            return next(field for field in self._financing(owner, values) if field.field == name)
        return self._field(owner, name, self._display_fact(values, name), overlay=overlay)

    def require_field(self, field_id: str, *, overlay: bool = True) -> FicheField:
        field = self.field(field_id, overlay=overlay)
        if field is None or not field.editable:
            raise LookupError("Editable field not found.")
        return field

    def opportunities(self) -> list[FicheOpportunity]:
        vehicles: dict[str, list[FicheVehicle]] = defaultdict(list)
        for key, values in self.state.vehicles.items():
            declaration = self.state.history[key]
            owner = self._owner(declaration)
            opportunity_id = self.state.vehicle_owners[key]
            vehicles[opportunity_id].append(FicheVehicle(
                id=key, opportunity_id=opportunity_id, evidence=_evidence(declaration),
                fields=self._fields(owner, values, VEHICLE_FIELDS + SCOPED_FIELDS),
                financing=self._financing(owner, values),
                follow_up_fields=self._fields(owner, {}, FOLLOW_UP_FIELDS),
            ))
        plans = []
        for key, values in self.state.opportunities.items():
            declaration = self.state.history[key]
            owner = self._owner(declaration)
            plans.append(FicheOpportunity(
                id=key, evidence=_evidence(declaration),
                fields=self._fields(owner, values, OPPORTUNITY_FIELDS + SCOPED_FIELDS),
                financing=self._financing(owner, values),
                follow_up_fields=self._fields(owner, {}, FOLLOW_UP_FIELDS),
                vehicles=vehicles[key],
            ))
        return plans

    def events(self, kinds: set[str]) -> list[FicheEvent]:
        return [
            self._event(item)
            for key, item in self.state.events.items()
            if key in self.current and item.kind in kinds
        ]

    def quotations(self) -> list[FicheQuotation]:
        return [
            FicheQuotation(
                id=key, owner=self._owner(quote.request), status=quote.status,
                historical=quote.request.key not in self.current,
                request=self._event(quote.request),
                outcome=self._event(quote.resolution) if quote.resolution else None,
            )
            for key, quote in self.state.quotations.items()
        ]

    def inactive_scopes(self) -> tuple[set[str], set[str]]:
        inactive_vehicles = {
            item.key
            for record in self.snapshot.records if isinstance(record, Review)
            for item in record.operations
            if item.operation.operation == "create_vehicle" and item.key not in self.current
        }
        projects_with_current_vehicles = {
            owner_id for vehicle_id, owner_id in self.state.vehicle_owners.items()
            if vehicle_id not in inactive_vehicles
        }
        inactive_projects = {
            key for key in self.state.opportunities
            if key not in projects_with_current_vehicles
            and not self.state.is_current(self.state.history[key])
        }
        return inactive_projects, inactive_vehicles

    def history(self) -> list[FicheChange]:
        changes: dict[str, FicheChange] = {}
        for record in self.snapshot.records:
            if isinstance(record, ManualSalesEdit):
                continue  # These records have their own structured history.
            if isinstance(record, ManualEdit):
                change = record.change
                key = _field_id(change.owner, change.field)
                action = {
                    "set": "manual_set", "clear": "manual_clear", "unlock": "manual_unlock",
                    "accept_city": "manual_accept_city", "reject_city": "manual_reject_city",
                }[change.action]
                changes[str(record.id)] = FicheChange(
                    id=str(record.id), owner=change.owner, action=action,
                    status="manual_override" if self.overrides.get(key) == record else "historical",
                    recorded_at=record.timestamp, field_id=key, actor_id=record.actor_id,
                    reason=change.reason, verification_reference=change.verification_reference,
                    target_id=change.proposal_id,
                    previous=change.previous, result=change.result,
                    was_locked=change.was_locked,
                    locked=change.was_locked if change.action == "reject_city" else change.action != "unlock",
                    fact=FicheFact(
                        field=change.field, value=change.result.value, currency=change.result.currency
                    ),
                )
                continue
            if isinstance(record, ManualCity):
                field_id = _field_id(self.owner, "city")
                current = self.overrides.get(field_id) is record
                key = str(record.request_id)
                changes[key] = FicheChange(
                    id=key, owner=self.owner, action="manual_city",
                    status="manual_override" if current else "historical",
                    recorded_at=record.created_at, fact=FicheFact(field="city", value=record.value),
                    field_id=field_id, result=FieldValue(value=record.value, observation_id=key),
                    locked=True,
                )
                continue
            for item in record.operations:
                op = item.operation
                target = getattr(op, "target_operation_id", None)
                # Revisions without a payload inherit their target's public owner.
                prior = changes[target] if target else None
                owner = prior.owner if prior else self._owner(item)
                status = "historical"
                if item.key in self.disputed:
                    status = "disputed"
                elif item.key in self.current or (
                    target and not (item.field or item.kind) and item.key in self.state.history
                ):
                    status = _mode(item)
                fact = _fact(item) if item.field else None
                changes[item.key] = FicheChange(
                    id=item.key, owner=owner, action=op.operation, status=status,
                    evidence=_evidence(item), target_id=target,
                    retracted_by=self.retractions.get(item.key),
                    resolution=getattr(op, "resolution", None),
                    fact=fact,
                    event=_event_details(item) if item.kind else None,
                    field_id=_field_id(owner, fact.field) if fact else (prior.field_id if prior else None),
                    previous=prior.result if prior else None,
                    result=FieldValue(
                        value=fact.value, currency=fact.currency, observation_id=item.key,
                    ) if fact else (FieldValue() if op.operation == "clear_fact" else None),
                )
        return list(changes.values())

    def profile(self) -> list[FicheField]:
        return self._fields(self.owner, self.state.profile, PROFILE_FIELDS)

    def follow_up_fields(self) -> list[FicheField]:
        return self._fields(self.owner, {}, FOLLOW_UP_FIELDS)

    def field_history(self, field_id: str) -> FicheFieldHistory:
        current = self.field(field_id)
        changes = [item for item in self.history() if item.field_id == field_id]
        if current is None:
            if not changes:
                raise LookupError("Field not found.")
            current = FicheField(
                id=field_id, owner=changes[-1].owner, field=field_id.rsplit(":", 1)[-1],
                status="historical",
            )
        return FicheFieldHistory(revision=self.snapshot.revision, current=current, history=changes)


@dataclass(frozen=True)
class QueueProject:
    stage: FicheField
    vehicle_models: dict[str, FicheField]
    active: bool
    payment_method: FicheField
    vehicle_payments: list[FicheField]


@dataclass(frozen=True)
class FicheSalesQueue:
    projects: dict[str, QueueProject]
    quotations: list[FicheQuotation]
    records: list[SalesRecord]
    callback_permission: bool | None


def project_sales_queue(conversation_id: UUID, snapshot: FicheSnapshot) -> FicheSalesQueue:
    """Reuse fiche decisions without constructing a full public dossier or history."""
    fiche = _FicheProjection(conversation_id, snapshot)
    inactive_projects, inactive_vehicles = fiche.inactive_scopes()
    models: dict[str, dict[str, FicheField]] = defaultdict(dict)
    payments: dict[str, list[FicheField]] = defaultdict(list)
    for key, values in fiche.state.vehicles.items():
        if key not in inactive_vehicles:
            owner = fiche.owners["vehicle", key]
            project_id = fiche.state.vehicle_owners[key]
            models[project_id][key] = fiche._field(owner, "model", values.get("model"))
            payments[project_id].append(
                fiche._field(owner, "payment_method", values.get("payment_method")),
            )
    projects = {
        key: QueueProject(
            fiche._field(fiche.owners["opportunity", key], "sales_stage", None),
            models[key], key not in inactive_projects,
            fiche._field(fiche.owners["opportunity", key], "payment_method", values.get("payment_method")),
            payments[key],
        )
        for key, values in fiche.state.opportunities.items()
    }
    open_projects = {
        key for key, project in projects.items()
        if project.active and not closed_stage(project.stage)
    }
    records = sales_records(
        record for record in snapshot.records if isinstance(record, ManualSalesEdit)
    )
    return FicheSalesQueue(
        projects,
        actionable_quotations(fiche.quotations(), open_projects, inactive_vehicles),
        list(records.values()), snapshot.state.permission("call"),
    )


def read_fiche(
    sessions: sessionmaker[Session], *, user_id: UUID, conversation_id: UUID
) -> ClientFiche:
    store = PersistentConversationAnalysis(sessions, user_id=user_id, conversation_id=conversation_id)
    with sessions.begin() as db:
        conversation, contact = queries.fiche_identity(
            db, user_id=user_id, conversation_id=conversation_id
        )
        contact_owner = FicheOwner(kind="contact", id=str(contact.id))
        identity = FicheContact(id=contact.id, fields=[
            FicheField(
                id=_field_id(contact_owner, field), field=field, owner=contact_owner, value=value,
                    status="provider_metadata" if value else "unknown",
            )
            for field, value in (
                ("profile_name", contact.profile_name or None),
                ("phone_number", contact.phone_number or None),
            )
        ])
        account_id = conversation.whatsapp_account_id
        snapshot = store.read_snapshot(db)

    fiche = _FicheProjection(conversation_id, snapshot)
    profile = fiche.profile()
    opportunities = fiche.opportunities()
    follow_up_fields = fiche.follow_up_fields()
    history = fiche.history()
    latest = next((record for record in reversed(snapshot.records) if isinstance(record, Review)), None)
    result = ClientFiche(
        conversation_id=conversation_id, whatsapp_account_id=account_id, contact=identity,
        revision=snapshot.revision, profile=profile, opportunities=opportunities,
        qualification=fiche.events(QUALIFICATION), sales_progress=fiche.events(SALES_PROGRESS),
        quotations=fiche.quotations(), follow_up=fiche.events(FOLLOW_UP),
        follow_up_fields=follow_up_fields,
        unanswered_questions=fiche.events({"unanswered_question"}),
        other_events=fiche.events(
            {item.kind for item in snapshot.state.events.values()} - (
                QUALIFICATION | SALES_PROGRESS | FOLLOW_UP | {"unanswered_question"}
            )
        ),
        history=history,
        extraction_outcome=processing_outcome(latest.issues, len(latest.operations)) if latest else None,
    )
    state = snapshot.state
    inactive_projects, inactive_vehicles = fiche.inactive_scopes()
    result.sales = build_assistance(
        result, list(sales_records(
            record for record in snapshot.records if isinstance(record, ManualSalesEdit)
        ).values()),
        inactive_projects=inactive_projects, inactive_vehicles=inactive_vehicles,
        callback_permission=state.permission("call"),
    )
    return result


def save_sales_entry(
    sessions: sessionmaker[Session], *, user_id: UUID, conversation_id: UUID, request: SaveSalesEntry,
) -> SavedSalesEntry:
    store = PersistentConversationAnalysis(sessions, user_id=user_id, conversation_id=conversation_id)
    with sessions.begin() as db:
        snapshot = store.read_snapshot(db, for_update=True)
        if snapshot.revision != request.expected_revision:
            raise StaleFiche("Client fiche changed. Reload before editing.")
        records = sales_records(record for record in snapshot.records if isinstance(record, ManualSalesEdit))
        previous = records.get(request.id) if request.id else None
        if request.id and previous is None:
            raise LookupError("Sales record not found.")
        if (
            previous is None and request.entry.opportunity_id is not None
            and request.entry.opportunity_id not in snapshot.state.opportunities
        ):
            raise InvalidFieldEdit("Unknown purchasing project.")
        validate_sales_change(request.entry, previous.entry if previous else None,
                              callback_permission=snapshot.state.permission("call"))
        if previous and previous.entry == request.entry:
            return SavedSalesEntry(id=previous.id, revision=snapshot.revision)
        entry_id = request.id or uuid4()
        revision = snapshot.revision + 1
        store.append_manual_record(
            db, position=revision, request_id=uuid4(),
            change=ManualSalesChange(id=entry_id, entry=request.entry),
        )
        return SavedSalesEntry(id=entry_id, revision=revision)


def read_field_history(
    sessions: sessionmaker[Session], *, user_id: UUID, conversation_id: UUID, field_id: str
) -> FicheFieldHistory:
    store = PersistentConversationAnalysis(sessions, user_id=user_id, conversation_id=conversation_id)
    with sessions.begin() as db:
        snapshot = store.read_snapshot(db)
    return _FicheProjection(conversation_id, snapshot).field_history(field_id)


def edit_field(
    sessions: sessionmaker[Session], *, user_id: UUID, conversation_id: UUID,
    field_id: str, request: EditFicheField,
) -> FicheFieldHistory:
    store = PersistentConversationAnalysis(sessions, user_id=user_id, conversation_id=conversation_id)
    with sessions.begin() as db:
        snapshot = store.read_snapshot(db, for_update=True)
        fiche = _FicheProjection(conversation_id, snapshot)
        current = fiche.require_field(field_id)
        if snapshot.revision != request.expected_revision:
            raise StaleFiche("Client fiche changed. Reload before editing.")
        lender_set = current.field == "lender_decision" and request.action == "set"
        if lender_set != bool(request.verification_reference):
            raise InvalidFieldEdit(
                "A verification reference is required to record a lender decision and is only "
                "accepted for that action."
            )
        if current.field == "financing_eligibility" and request.action == "set" and not request.reason:
            raise InvalidFieldEdit("Record the basis for the salesperson's eligibility decision.")
        request_id = uuid4()
        if request.action in ("accept_city", "reject_city"):
            if current.field != "city":
                raise InvalidFieldEdit("Only city proposals can be reviewed.")
            proposal = fiche.city_review.proposals.get(request.proposal_id)
            if proposal is None:
                raise StaleFiche("This city proposal is no longer pending.")
            result = (
                manual_value("city", proposal.value, request_id)
                if request.action == "accept_city" else _audit_value(current)
            )
        elif request.action == "unlock":
            if not current.locked:
                raise StaleFiche("This field has no manual override.")
            intelligence = fiche.require_field(field_id, overlay=False)
            result = _audit_value(intelligence)
        elif request.action == "clear":
            result = FieldValue(observation_id=str(request_id))
        else:
            result = manual_value(current.field, request.value, request_id)
            if current.field in BUDGET_FIELDS:
                low = result.value if current.field == "budget_min" else fiche.require_field(
                    _field_id(current.owner, "budget_min")
                ).value
                high = result.value if current.field == "budget_max" else fiche.require_field(
                    _field_id(current.owner, "budget_max")
                ).value
                if _invalid_range(low, high):
                    raise InvalidFieldEdit("Minimum budget cannot exceed maximum budget.")
        record = store.append_manual_edit(
            db, position=snapshot.revision + 1, request_id=request_id,
            change=ManualChange(
                field=current.field, owner=current.owner, action=request.action,
                previous=_audit_value(current), result=result, was_locked=current.locked,
                reason=request.reason, verification_reference=request.verification_reference,
                proposal_id=request.proposal_id,
            ),
        )
        updated = FicheSnapshot(snapshot.state, [*snapshot.records, record], snapshot.revision + 1)
        return _FicheProjection(conversation_id, updated).field_history(field_id)
