"""Project sales assistance from the fiche and its salesperson-only ledger entries."""

from collections.abc import Iterable
from uuid import UUID

from app.customer_intelligence.fiche_schemas import (
    ClientFiche,
    FicheEvent,
    FicheField,
    FicheOpportunity,
    FicheQuotation,
    FicheVehicle,
)
from app.customer_intelligence.manual import InvalidFieldEdit, ManualSalesEdit
from app.customer_intelligence.sales_schemas import (
    Document,
    MissingInformation,
    ProjectSummary,
    Recommendation,
    SalesAssistance,
    SalesEntry,
    SalesHistoryEntry,
    SalesRecord,
    SalesSummary,
    SummaryGroup,
    Task,
)

IDENTITY = ("first_name", "last_name", "city", "profession", "company_name", "customer_type")
NEEDS = (
    "model",
    "trim",
    "quantity",
    "intended_usage",
    "desired_options",
    "purchase_timeline",
    "purchase_motivation",
    "has_trade_in",
)
FINANCING = (
    "payment_method",
    "budget_min",
    "budget_max",
    "down_payment",
    "monthly_payment",
    "financing_duration",
    "financing_application_status",
)
PROGRESS = (
    "sales_stage",
    "reported_sales_stage",
    "customer_reported_progress",
    "salesperson_reported_progress",
)
SIGNALS = {
    "ready_to_purchase",
    "deferred",
    "within_7_days",
    "within_30_days",
    "within_90_days",
    "over_90_days",
    "requirement",
    "objection",
    "agreed_appointment",
    "test_drive_request",
}
ACTIVE_TASKS = {"pending", "scheduled"}
RELEVANT = (*NEEDS, *FINANCING, *PROGRESS, "next_action")


def sales_records(records: Iterable[ManualSalesEdit]) -> dict[UUID, SalesRecord]:
    """Keep the latest entry and all of its manual snapshots, in commit order."""
    result: dict[UUID, SalesRecord] = {}
    for record in records:
        change = record.change
        item = result.get(change.id)
        if item is None:
            item = result[change.id] = SalesRecord(id=change.id, entry=change.entry, history=[])
        item.entry = change.entry
        item.history.append(SalesHistoryEntry(entry=change.entry, recorded_at=record.timestamp))
    return result


def validate_sales_change(
    entry: SalesEntry, previous: SalesEntry | None, *, callback_permission: bool | None
) -> None:
    if previous and (
        entry.kind != previous.kind or entry.opportunity_id != previous.opportunity_id
    ):
        raise InvalidFieldEdit("The record type and purchasing project cannot be changed.")
    if isinstance(entry, Document):
        if previous is None and entry.status != "requested":
            raise InvalidFieldEdit("Register a requested document before recording receipt.")
        if isinstance(previous, Document):
            order = ("requested", "received", "verified")
            if abs(order.index(entry.status) - order.index(previous.status)) > 1:
                raise InvalidFieldEdit("Document receipt must be recorded before verification.")
        return
    if isinstance(previous, Task):
        if previous.action != entry.action:
            raise InvalidFieldEdit("The follow-up type cannot be changed.")
        if previous.status not in ACTIVE_TASKS and entry.status != previous.status:
            raise InvalidFieldEdit("Completed and cancelled actions retain their outcome.")
    elif entry.status not in ACTIVE_TASKS:
        raise InvalidFieldEdit("Create an open action before recording its outcome.")
    if (
        entry.action == "callback"
        and entry.status in ACTIVE_TASKS
        and callback_permission is not True
    ):
        raise InvalidFieldEdit("An open callback requires current permission to call.")


def _known(field: FicheField | None) -> bool:
    return bool(
        field
        and field.value is not None
        and field.document_status not in {"reported_missing", "planned"}
        and not field.budget_range_conflict
        and field.status in {"explicit", "manual_override", "provider_metadata"}
    )


def effective_payment_method(plan: FicheField | None, vehicle: FicheField | None) -> FicheField | None:
    # A locked empty or disputed vehicle value blocks the shared plan default.
    if vehicle and (vehicle.value is not None or vehicle.locked or vehicle.status == "disputed"):
        return vehicle
    return plan


def _highlights(fields: list[FicheField], names: tuple[str, ...]) -> list[str]:
    available = {field.field: field for field in fields if _known(field)}
    return [available[name].id for name in names if name in available]


def closed_stage(field: FicheField) -> bool:
    return field.field == "sales_stage" and _known(field) and field.value in ("won", "lost")


def actionable_quotations(
    quotations: Iterable[FicheQuotation],
    open_projects: set[str],
    inactive_vehicles: set[str],
) -> list[FicheQuotation]:
    result = []
    for quote in quotations:
        owner = quote.request.owner
        project_id = owner.opportunity_id or (owner.id if owner.kind == "opportunity" else None)
        if (
            quote.status == "open"
            and not quote.historical
            and owner.id not in inactive_vehicles
            and (project_id is None or project_id in open_projects)
        ):
            result.append(quote)
    return result


def _uses_financing(field: FicheField | None) -> bool:
    return bool(_known(field) and field.value in ("financing", "leasing"))


def _qualification_open(field: FicheField | None) -> bool:
    return not _known(field) or field.value == "not_submitted"


def _missing(project: FicheOpportunity, vehicles: list[FicheVehicle]) -> list[MissingInformation]:
    """Collect only gaps that affect the current purchasing route."""
    result = []
    plan = {field.field: field for field in (*project.fields, *project.financing)}

    def require(name: str, field: FicheField | None, vehicle: FicheVehicle | None = None) -> None:
        if _known(field):
            return
        result.append(
            MissingInformation(
                field=name,
                opportunity_id=project.id,
                vehicle_id=vehicle.id if vehicle else None,
                status="disputed"
                if field and (field.status == "disputed" or field.budget_range_conflict)
                else "unknown",
            )
        )

    if not vehicles:
        require("model", None)
    if not any(_known(plan.get(name)) for name in ("budget_min", "budget_max")) and not any(
        field.field in {"budget_min", "budget_max"} and _known(field)
        for vehicle in vehicles
        for field in vehicle.financing
    ):
        require("budget_max", plan.get("budget_max"))
    # Use plan conditions as defaults, never another vehicle's conditions.
    method = plan.get("payment_method")
    scopes = [
        {field.field: field for field in (*vehicle.fields, *vehicle.financing)}
        for vehicle in vehicles
    ]
    scoped_methods = [scope.get("payment_method") for scope in scopes]
    has_scoped_method = any(_known(field) for field in scoped_methods)
    if not _known(method) and not has_scoped_method:
        require("payment_method", method)
    plan_qualification_open = _qualification_open(plan.get("financing_application_status"))
    # Ask once for a shared qualification if there are no known vehicle-specific terms or documents.
    shared_qualification = _uses_financing(method) and not any(
        scope.get("payment_method")
        and (scope["payment_method"].value is not None or scope["payment_method"].locked)
        or _known(scope.get("eligibility_support"))
        or not _qualification_open(scope.get("financing_application_status"))
        for scope in scopes
    )
    if shared_qualification and plan_qualification_open:
        require("eligibility_support", plan.get("eligibility_support"))
    for vehicle, specific, facts in zip(vehicles, scoped_methods, scopes, strict=True):
        require("model", facts.get("model"), vehicle)
        if not _known(method) and has_scoped_method:
            require("payment_method", specific, vehicle)
        effective = effective_payment_method(method, specific)
        if (
            not shared_qualification
            and _uses_financing(effective)
            and (effective is specific or plan_qualification_open)
            and _qualification_open(facts.get("financing_application_status"))
            and not _known(plan.get("eligibility_support"))
        ):
            require("eligibility_support", facts.get("eligibility_support"), vehicle)
    return result


def build_assistance(
    fiche: ClientFiche,
    records: list[SalesRecord],
    *,
    inactive_projects: set[str],
    inactive_vehicles: set[str],
    callback_permission: bool | None,
) -> SalesAssistance:
    fields = [*fiche.profile]
    projects, missing = [], []
    signals = [*fiche.qualification, *fiche.sales_progress]
    actionable = set()
    for project in fiche.opportunities:
        vehicles = [vehicle for vehicle in project.vehicles if vehicle.id not in inactive_vehicles]
        if project.id in inactive_projects:
            continue
        fields.extend([*project.fields, *project.financing])
        for vehicle in vehicles:
            fields.extend([*vehicle.fields, *vehicle.financing])
        projects.append(
            ProjectSummary(
                id=project.id,
                fields=_highlights(
                    [*project.fields, *project.financing, *project.follow_up_fields], RELEVANT
                ),
                vehicles=[
                    SummaryGroup(
                        id=vehicle.id,
                        fields=_highlights(
                            [*vehicle.fields, *vehicle.financing, *vehicle.follow_up_fields],
                            RELEVANT,
                        ),
                    )
                    for vehicle in vehicles
                ],
                signals=[
                    event.id
                    for event in signals
                    if event.kind in SIGNALS
                    and event.evidence.mode == "explicit"
                    and event.owner.id not in inactive_vehicles
                    and (event.owner.opportunity_id or event.owner.id) == project.id
                ][-4:],
            )
        )
        if not any(closed_stage(field) for field in project.fields):
            actionable.add(project.id)
            missing.extend(_missing(project, vehicles))

    def relevant(opportunity_id: str | None) -> bool:
        return opportunity_id is None or opportunity_id in actionable

    def event_project(event: FicheEvent) -> str | None:
        owner = event.owner
        return owner.opportunity_id or (owner.id if owner.kind == "opportunity" else None)

    def relevant_event(event: FicheEvent) -> bool:
        return event.owner.id not in inactive_vehicles and relevant(event_project(event))

    identity = _highlights(fiche.profile, IDENTITY)
    if not any(
        (field.id in identity or field.locked) and field.field in ("first_name", "last_name")
        for field in fiche.profile
    ):
        identity = (
            _highlights(fiche.contact.fields, ("profile_name", "phone_number"))[:1] + identity
        )

    reported_missing = [
        event.id
        for event in fiche.follow_up
        if event.kind == "missing_information" and relevant_event(event)
    ]
    unanswered = [event.id for event in fiche.unanswered_questions if relevant_event(event)]
    recommendation = None
    quotes = actionable_quotations(fiche.quotations, actionable, inactive_vehicles)
    quote = quotes[-1] if quotes else None
    call = next(
        (
            event
            for event in reversed(fiche.follow_up)
            if event.kind == "call_requested" and relevant_event(event)
        ),
        None,
    )
    if (
        call
        and callback_permission is True
        and not any(
            isinstance(record.entry, Task)
            and record.entry.action == "callback"
            and (
                record.entry.status in ACTIVE_TASKS
                or (
                    record.entry.status == "completed"
                    and next(
                        item.recorded_at
                        for item in record.history
                        if item.entry.status == "completed"
                    )
                    >= call.evidence.timestamp
                )
            )
            for record in records
        )
    ):
        recommendation = Recommendation(
            kind="callback",
            opportunity_id=event_project(call),
        )
    elif quote and not any(
        isinstance(record.entry, Task)
        and record.entry.action == "quotation"
        and record.entry.status in ACTIVE_TASKS
        and record.entry.opportunity_id == event_project(quote.request)
        for record in records
    ):
        recommendation = Recommendation(
            kind="quotation",
            opportunity_id=event_project(quote.request),
        )
    elif unanswered:
        recommendation = Recommendation(kind="review_questions")
    elif any(
        isinstance(record.entry, Document)
        and record.entry.status == "received"
        and relevant(record.entry.opportunity_id)
        for record in records
    ):
        recommendation = Recommendation(kind="verify_document")
    elif missing:
        gap = next((gap for gap in missing if gap.field == "model"), missing[0])
        recommendation = Recommendation(
            kind="confirm_model" if gap.field == "model" else "clarify_information",
            opportunity_id=gap.opportunity_id,
            field=gap.field,
        )
    elif actionable:
        recommendation = Recommendation(
            kind="review_progress",
            opportunity_id=next(project.id for project in projects if project.id in actionable),
        )
    return SalesAssistance(
        summary=SalesSummary(
            identity=identity,
            projects=projects,
            historical_vehicle_count=len(inactive_vehicles),
            disputed_count=sum(
                field.status == "disputed"
                or bool(field.conflicting_observation_ids)
                or field.budget_range_conflict
                for field in fields
            ),
        ),
        missing=missing,
        reported_missing_event_ids=reported_missing,
        unanswered_event_ids=unanswered,
        records=records,
        callback_permission=callback_permission,
        recommendation=recommendation,
    )
