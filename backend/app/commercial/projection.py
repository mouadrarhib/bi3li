"""Compact, time-independent commercial facts derived solely from the Client Fiche."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel, Field

from app.commercial.schemas import (
    ActionStatus,
    ActionType,
    ProjectContext,
    SalesStage,
    VehicleContext,
)
from app.customer_intelligence.fiche import QueueProject, project_sales_queue
from app.customer_intelligence.manual import ManualEdit
from app.customer_intelligence.persistence import FicheSnapshot, restore_fiche_snapshot
from app.customer_intelligence.queries import FicheLedgerRow
from app.customer_intelligence.sales import ACTIVE_TASKS, effective_payment_method
from app.customer_intelligence.sales_schemas import Task
from app.notifications.scheduling import Reminder, action_reminder
from app.resource_library.models import VehicleModel


def normalize_model_name(name: str) -> str:
    return " ".join(name.casefold().split())


class ModelCatalog:
    def __init__(self, models: Sequence[VehicleModel]) -> None:
        self.ids: set[UUID] = set()
        candidates: dict[str, set[UUID]] = {}
        for model in models:
            self.ids.add(model.id)
            if not model.archived:
                for name in (model.model, f"{model.make} {model.model}"):
                    candidates.setdefault(normalize_model_name(name), set()).add(model.id)
        self.by_name = {key: next(iter(ids)) for key, ids in candidates.items() if len(ids) == 1}

    def resolve(self, key: str | None, accepted: UUID | None) -> UUID | None:
        if accepted is not None and accepted in self.ids:
            return accepted
        return self.by_name.get(key) if key is not None else None


class ProjectVehicle(BaseModel):
    id: str
    model: str | None
    model_key: str | None
    accepted_model_id: UUID | None


type PaymentBucket = Literal["cash", "financing", "leasing", "other", "mixed", "unspecified"]


class StageTransition(BaseModel):
    stage: SalesStage | None
    recorded_at: datetime


def stage_transitions(snapshot: FicheSnapshot) -> dict[str, list[StageTransition]]:
    history: dict[str, list[StageTransition]] = defaultdict(list)
    for edit in snapshot.records:
        if not isinstance(edit, ManualEdit):
            continue
        change = edit.change
        if change.owner.kind != "opportunity" or change.field != "sales_stage":
            continue
        timeline = history[change.owner.id]
        stage = cast(SalesStage, change.result.value) if change.action == "set" else None
        if stage != (timeline[-1].stage if timeline else None):
            timeline.append(StageTransition(stage=stage, recorded_at=edit.timestamp))
    return history


def payment_bucket(project: QueueProject) -> PaymentBucket:
    effective = (
        [effective_payment_method(project.payment_method, field) for field in project.vehicle_payments]
        or [project.payment_method]
    )
    methods = {
        field.value for field in effective if field and field.status in {"explicit", "manual_override"}
        and isinstance(field.value, str) and field.value in {"cash", "financing", "leasing", "other"}
    }
    if len(methods) > 1:
        return "mixed"
    return cast(PaymentBucket, next(iter(methods), "unspecified"))


class ProjectFacts(BaseModel):
    id: str
    sales_stage: SalesStage | None
    active: bool
    vehicles: list[ProjectVehicle]
    payment: PaymentBucket = "unspecified"
    stage_history: list[StageTransition] = Field(default_factory=list)

    def context(self, catalog: ModelCatalog) -> ProjectContext:
        return ProjectContext(
            id=self.id, sales_stage=self.sales_stage,
            vehicles=[
                VehicleContext(
                    id=vehicle.id, model=vehicle.model,
                    model_id=catalog.resolve(vehicle.model_key, vehicle.accepted_model_id),
                )
                for vehicle in self.vehicles
            ],
        )


class ActionFacts(BaseModel):
    id: str
    type: ActionType
    status: ActionStatus
    title: str | None = None
    created_at: datetime
    due_at: datetime | None = None
    project_id: str | None = None
    vehicle_id: str | None = None
    record_id: str
    control: Literal["fiche_sales_record", "fiche_quotation"]
    message_id: UUID | None = None
    reminder: Reminder | None = None


class FicheFacts(BaseModel):
    revision: int = 0
    callback_allowed: bool | None = None
    projects: list[ProjectFacts] = Field(default_factory=list)
    actions: list[ActionFacts] = Field(default_factory=list)


def build_fiche_facts(conversation_id: UUID, entries: Sequence[FicheLedgerRow]) -> FicheFacts:
    if not entries:
        return FicheFacts()
    snapshot = restore_fiche_snapshot(conversation_id, entries, reuse_verified_bindings=True)
    sales = project_sales_queue(conversation_id, snapshot)
    history = stage_transitions(snapshot)
    projects = []
    for project_id, project in sales.projects.items():
        vehicles = []
        for vehicle_id, field in project.vehicle_models.items():
            model = (
                field.value
                if field.status in {"explicit", "manual_override"} and isinstance(field.value, str)
                else None
            )
            vehicles.append(ProjectVehicle(
                id=vehicle_id, model=model, model_key=normalize_model_name(model) if model else None,
                accepted_model_id=field.catalog_vehicle_id if model else None,
            ))
        projects.append(ProjectFacts(
            id=project_id, active=project.active, vehicles=vehicles,
            sales_stage=cast(SalesStage | None, project.stage.value)
            if project.stage.status == "manual_override" else None,
            payment=payment_bucket(project),
            stage_history=history.get(project_id, []),
        ))

    actions = []
    for record in sales.records:
        entry = record.entry
        if isinstance(entry, Task):
            if entry.status not in ACTIVE_TASKS:
                continue
            action_type, due_at = entry.action, entry.due_at
        else:
            if entry.status == "verified":
                continue
            action_type = (
                "document_receipt" if entry.status == "requested" else "document_verification"
            )
            due_at = None
        actions.append(ActionFacts(
            id=f"{conversation_id}:sales:{record.id}", type=action_type, status=entry.status,
            title=entry.title, created_at=record.history[0].recorded_at, due_at=due_at,
            project_id=entry.opportunity_id, record_id=str(record.id), control="fiche_sales_record",
            reminder=action_reminder(record),
        ))
    for quote in sales.quotations:
        owner = quote.owner
        actions.append(ActionFacts(
            id=f"{conversation_id}:quote:{quote.id}", type="quotation_request", status="open",
            created_at=quote.request.evidence.timestamp, record_id=quote.id,
            project_id=owner.opportunity_id or (owner.id if owner.kind == "opportunity" else None),
            vehicle_id=owner.id if owner.kind == "vehicle" else None,
            control="fiche_quotation", message_id=quote.request.evidence.message_id,
        ))
    return FicheFacts(
        revision=snapshot.revision, callback_allowed=sales.callback_permission,
        projects=projects, actions=actions,
    )
