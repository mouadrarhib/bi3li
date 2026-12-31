import json
from dataclasses import asdict, dataclass
from logging import getLogger
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import ai_scope
from app.assistance.queries import inbox_version
from app.assistance.schemas import AssistanceReason, AssistanceSignal
from app.assistance.service import record_locked
from app.customer_intelligence.assistance import request_signals
from app.customer_intelligence.contract import proposed_catalog_id
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.state import CustomerState
from app.customer_intelligence.views import (
    catalog_exclusions_for_message,
    catalog_ids_for_message,
    vehicle_context,
)
from app.reply_suggestions.prompts import AUTOMATIC_REPLY, SUGGEST_REPLY
from app.reply_suggestions.schemas import (
    MAX_APPROVED_CHARS,
    MAX_SUPPORTING_RESOURCES,
    AutomaticAction,
    AutomaticReplyProposal,
    CatalogAction,
    CatalogSend,
    ContextualVehicleEvidence,
    ReplyProposal,
    SuggestedReply,
    VehiclePhotosAction,
)
from app.resource_library.queries import (
    approved_text_items,
    automatic_vehicle_photos,
    automatically_approved_items,
    catalog_vehicles,
    lock_shareable_items,
    non_photo_resource_ids,
    vehicles_with_automatic_photos,
)
from app.resource_library.schemas import (
    AUTOMATIC_KINDS,
    AutomaticUse,
    CatalogResource,
    CatalogVehicle,
    ItemView,
)
from app.resource_library.service import ResourceLibrary
from app.resource_library.vehicle_resolution import catalog_matches, reference_matches
from app.resource_recommendations import queries as inbox
from app.whatsapp.media import MediaStorage

RESOURCE_LIMIT = 32
APPROVED_TEXT_LIMIT = 36
MAX_OUTPUT_BYTES = 4_096
logger = getLogger("uvicorn.error.bi3li.automatic_sending")


@dataclass(frozen=True, repr=False)
class ApprovedText:
    id: UUID
    resource_id: UUID
    language: str
    text: str

    def prompt_data(self) -> dict[str, object]:
        return asdict(self) | {"id": str(self.id), "resource_id": str(self.resource_id)}


def _approved_texts(
    db: Session, user_id: UUID, resource_ids: set[UUID]
) -> dict[UUID, ApprovedText]:
    if not resource_ids:
        return {}
    items = approved_text_items(
        db,
        user_id,
        resource_ids,
        limit=APPROVED_TEXT_LIMIT,
        max_chars=MAX_APPROVED_CHARS,
    )
    return {
        item.id: ApprovedText(item.id, item.resource_id, item.language, item.text)
        for item in items
        if item.language is not None and item.text is not None
    }


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys.")
    return result


def _parse(raw: str, *, automatic: bool = False) -> ReplyProposal | AutomaticReplyProposal:
    try:
        if len(raw.encode()) > MAX_OUTPUT_BYTES:
            raise ValueError("Oversized JSON.")
        response = json.loads(raw, object_pairs_hook=_unique_keys)
        if automatic:
            return AutomaticReplyProposal.model_validate(response)
        return ReplyProposal.model_validate(response)
    except (ValueError, RecursionError):
        raise ExtractionError("Invalid reply completion.") from None


def _handoff(signals: set[AssistanceSignal] | None = None) -> SuggestedReply:
    result = SuggestedReply(
        suggested_reply=None, supporting_resource_ids=[], human_assistance_required=True
    )
    if signals:
        result._assistance = signals
    return result


def _automatic_items(
    db: Session, user_id: UUID, resources: dict[UUID, CatalogResource]
) -> dict[UUID, ItemView]:
    rows = automatically_approved_items(db, user_id, set(resources), limit=RESOURCE_LIMIT)
    items = {}
    for row in rows:
        item = ItemView.model_validate(row)
        if item.kind not in AUTOMATIC_KINDS[item.automatic_use]:
            continue
        items[item.id] = item
    return items


def _select_automatic_item(
    action: AutomaticAction,
    items: dict[UUID, ItemView],
    resources: dict[UUID, CatalogResource],
    text: str,
    quoted_vehicles: set[str],
    catalog: dict[UUID, CatalogVehicle],
    verified: frozenset[UUID] = frozenset(),
    excluded: frozenset[UUID] = frozenset(),
    contextual: ContextualVehicleEvidence | None = None,
) -> tuple[ItemView | None, str | None]:
    item = items.get(action.item_id)
    if item is None:
        return None, "item_not_approved_for_automatic_sending"
    if item.automatic_use != action.use:
        return None, "item_approved_for_different_use"
    if item.language is not None and item.language != action.language:
        return None, "item_language_mismatch"
    if item.kind == "text" and (not item.language or not item.text):
        return None, "item_text_unavailable"
    if action.vehicle_id != resources[item.resource_id].vehicle_id:
        return None, "item_vehicle_mismatch"
    reason = _automatic_vehicle_rejection(
        action.vehicle_id, action.vehicle_evidence, text, quoted_vehicles, catalog,
        verified, excluded, contextual,
    )
    return (None, reason) if reason else (item, None)


def _automatic_vehicle_rejection(
    vehicle_id: UUID | None,
    citation: str | None,
    text: str,
    quoted_vehicles: set[str],
    catalog: dict[UUID, CatalogVehicle],
    verified: frozenset[UUID],
    excluded: frozenset[UUID],
    contextual: ContextualVehicleEvidence | None,
) -> str | None:
    if vehicle_id is None:
        if citation is None and not quoted_vehicles:
            return None
        return "unexpected_vehicle_evidence"
    if vehicle_id not in catalog:
        return "catalog_vehicle_not_active"
    if vehicle_id in excluded:
        return "vehicle_explicitly_excluded"
    if verified and verified != {vehicle_id}:
        return "current_vehicle_evidence_conflicts"
    if quoted_vehicles and quoted_vehicles != {catalog[vehicle_id].name}:
        return "quoted_vehicle_conflicts"
    named = catalog_matches(text, catalog) - excluded
    if named and named != {vehicle_id}:
        return "current_vehicle_reference_conflicts"
    if contextual is not None and contextual.vehicle_id == vehicle_id:
        return None
    if _matches_vehicle(
        vehicle_id, citation, text, quoted_vehicles, catalog, verified, excluded,
    ):
        return None
    return "vehicle_evidence_not_verified"


def contextual_vehicle_evidence(
    state: CustomerState, message_id: UUID, vehicle_id: UUID,
) -> ContextualVehicleEvidence | None:
    """Bind the latest scoped inquiry to one still-current customer selection."""
    requests = [
        item for item in state.active_signals
        if item.inbox is not None and item.inbox.message_id == message_id
    ]
    if any(item.compared for item in requests):
        return None
    scopes = {item.vehicle_id for item in requests if item.vehicle_id is not None}
    if len(scopes) != 1:
        return None
    scope = next(iter(scopes))
    inquiry = next(
        (item for item in requests if item.kind == "general_inquiry" and item.vehicle_id == scope),
        None,
    )
    if inquiry is None or inquiry.inbox is None:
        return None
    models = [
        model for facts in state.vehicles.values()
        if (model := facts.get("model")) is not None and state.is_current(model)
    ]
    # Another still-current model (including one that has no catalog link) is ambiguous.
    if {proposed_catalog_id(model.operation) for model in models} != {vehicle_id}:
        return None
    selection = state.vehicles.get(scope, {}).get("model")
    if (
        selection is None or selection not in models or selection.inbox is None
        or selection.operation.subject != "customer"
        or (selection.inbox.timestamp, selection.inbox.message_id)
        >= (inquiry.inbox.timestamp, inquiry.inbox.message_id)
    ):
        return None
    return ContextualVehicleEvidence(
        vehicle_id, inquiry.key, selection.key, selection.inbox.message_id
    )


def _matches_vehicle(
    vehicle_id: UUID,
    evidence: str | None,
    text: str,
    quoted_vehicles: set[str],
    catalog: dict[UUID, CatalogVehicle],
    verified: frozenset[UUID],
    excluded: frozenset[UUID],
) -> bool:
    vehicle = catalog.get(vehicle_id)
    if not vehicle or (quoted_vehicles and quoted_vehicles != {vehicle.name}):
        return False
    quoted = frozenset(entry.id for entry in catalog.values() if entry.name in quoted_vehicles)
    if reference_matches(
        vehicle_id, None, text, catalog, verified=verified, quoted=quoted, excluded=excluded,
    ):
        return True
    if evidence is None:
        return False
    return reference_matches(
        vehicle_id, evidence, text, catalog, verified=verified, quoted=quoted, excluded=excluded,
    )


_CATALOG_COPY = {
    "fr": {
        "ask_model": "Quel modèle vous intéresse ?",
        "list_models": "Voici quelques modèles du catalogue : {names}. Lequel vous intéresse ?",
        "select_model": "D’accord pour {names}. Qu’aimeriez-vous savoir sur ce modèle ?",
    },
    "arabizi": {
        "ask_model": "Achmen modèle kayhemmek ?",
        "list_models": "Hadi chi modèles f catalogue : {names}. Achmen wa7ed kayhemmek ?",
        "select_model": "Wakha, {names}. Chno bghiti t3ref 3la had modèle ?",
    },
    "darija": {
        "ask_model": "أشنو هو الموديل اللي مهتم بيه؟",
        "list_models": "ها بعض الموديلات فالكتالوج: {names}. أشنو الموديل اللي مهتم بيه؟",
        "select_model": "واخا، واش كاين شي حاجة بغيتي تعرفها على {names}؟",
    },
}


def _select_catalog_reply(
    action: CatalogAction,
    catalog: dict[UUID, CatalogVehicle],
    latest_text: str,
    quoted_vehicles: set[str],
    verified: frozenset[UUID] = frozenset(),
    excluded: frozenset[UUID] = frozenset(),
) -> CatalogSend | None:
    if not catalog or not set(action.vehicle_ids) <= catalog.keys():
        return None
    vehicles = tuple(catalog[vehicle_id] for vehicle_id in action.vehicle_ids)
    if action.intent == "select_model":
        (vehicle,) = vehicles
        if not _matches_vehicle(
            vehicle.id, action.vehicle_evidence, latest_text, quoted_vehicles,
            catalog, verified, excluded,
        ):
            return None
    rendered = _CATALOG_COPY[action.language][action.intent].format(
        names=", ".join(vehicle.name for vehicle in vehicles)
    )
    # A standalone clarification contains no facts, but still requires an active catalog.
    return CatalogSend(rendered, vehicles or (next(iter(catalog.values())),))


def needs_human_review(state: CustomerState, burst: set[UUID]) -> bool:
    sensitive_events = {
        "call_requested",
        "pricing_request",
        "negotiation",
        "quotation_request",
        "financing_inquiry",
        "financing_discussion_request",
        "financing",
        "financing_approved",
        "financing_blocked",
        "budget",
    }
    return any(
        evidence.inbox is not None
        and evidence.inbox.message_id in burst
        and (
            evidence.kind in sensitive_events
            or evidence.field
            in {
                "budget_min", "budget_max", "down_payment", "monthly_payment", "financing_duration",
                "bank_relationship", "bank_account_activity", "financing_application_status",
                "eligibility_support",
            }
            or (evidence.field == "payment_method" and evidence.value in {"financing", "leasing"})
            or (
                evidence.kind == "action_requested"
                and evidence.operation.event.action in {"call", "quotation", "financing_discussion"}
            )
        )
        for evidence in state.history.values()
    )


def suggest_reply(
    sessions: sessionmaker[Session],
    provider: DeepSeekExtractor,
    storage: MediaStorage,
    guidance: dict[str, str],
    *,
    user_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    burst_message_ids: tuple[UUID, ...] = (),
    automatic: bool = False,
    on_demand: bool = False,
) -> SuggestedReply:
    scope = {"user_id": user_id, "conversation_id": conversation_id}
    intelligence = PersistentConversationAnalysis(
        sessions, user_id=user_id, conversation_id=conversation_id
    )
    with sessions.begin() as db:
        version = inbox_version(db, **scope) if on_demand else None
        turn = inbox.customer_turn(db, user_id, conversation_id, message_id)
        earlier_messages = tuple(
            inbox.customer_turn(db, user_id, conversation_id, earlier_id)
            for earlier_id in burst_message_ids
        )
        context = inbox.conversation_context(
            db,
            user_id,
            conversation_id,
            turn,
            customer_burst=earlier_messages,
        )
        state = intelligence.state_through(db, turn.timestamp, message_id)
        resources = {
            resource.id: resource
            for resource in ResourceLibrary(db, user_id).recommendation_catalog(
                storage, limit=RESOURCE_LIMIT
            )
        }
        texts = _approved_texts(db, user_id, set(resources))
        items = _automatic_items(db, user_id, resources) if automatic else {}
        catalog = catalog_vehicles(db, user_id) if automatic else {}
        photo_vehicles = vehicles_with_automatic_photos(db, user_id) if automatic else set()
        prompt_resource_ids = (
            non_photo_resource_ids(db, user_id, set(resources)) if automatic else resources.keys()
        )
    verified_models = catalog_ids_for_message(state, message_id) if automatic else frozenset()
    excluded_models = catalog_exclusions_for_message(state, message_id) if automatic else frozenset()
    customer_message: dict[str, object] = {"source": turn.source, "text": turn.text}
    sent = context.get("previously_sent")
    quoted_vehicles = set()
    if isinstance(sent, list):
        quoted_resources = [reference for reference in sent if reference.get("quoted")]
        if quoted_resources:
            customer_message["quoted_resources"] = quoted_resources
            quoted_vehicles = {reference["vehicle"] for reference in quoted_resources}
    context.update(
        customer_message=customer_message,
        verified_intelligence=vehicle_context(state),
        resources=[
            resource.model_dump(mode="json")
            for resource in resources.values()
            if resource.id in prompt_resource_ids
        ],
        approved_texts=[text.prompt_data() for text in texts.values()],
    )
    if automatic:
        context["automatic_items"] = [
            item.model_dump(
                mode="json",
                include={"id", "resource_id", "title", "kind", "language", "text", "automatic_use"},
            )
            | {
                "vehicle_id": str(vehicle)
                if (vehicle := resources[item.resource_id].vehicle_id)
                else None
            }
            for item in items.values()
        ]
        context["vehicle_catalog"] = [
            vehicle.model_dump(mode="json") | {
                "has_approved_photos": vehicle.id in photo_vehicles,
                "approved_information_ids": [
                    str(item.id)
                    for item in items.values()
                    if item.automatic_use == AutomaticUse.INFORMATION
                    and resources[item.resource_id].vehicle_id == vehicle.id
                ],
            }
            for vehicle in catalog.values()
        ]
    if guidance:
        # Keep the shared guidance before per-customer data for prefix caching.
        context = {"guidance": guidance, **context}

    prompt = AUTOMATIC_REPLY if automatic else SUGGEST_REPLY
    with ai_scope(user_id, "automatic_reply" if automatic else "reply"):
        completion = provider.complete_json(prompt, context, max_tokens=512, thinking="disabled")
    try:
        response = _parse(completion.raw_json, automatic=automatic)
    except ExtractionError:
        if automatic:
            logger.info("automatic_reply source_message_id=%s decision=invalid_envelope", message_id)
            return _handoff()
        raise
    action = None
    decision = response.decision if isinstance(response, AutomaticReplyProposal) else None
    if automatic:
        logger.info("automatic_reply source_message_id=%s decision=%s", message_id, decision)
    proposal = response if isinstance(response, ReplyProposal) else None
    conflicting_review = False
    if isinstance(response, AutomaticReplyProposal) and decision not in {
        "consent_withdrawn",
        "no_reply",
    }:
        if response.review_reply is not None:
            conflicting_review = not isinstance(
                response.review_reply, dict
            ) or response.review_reply.get("kind") not in {"greeting", "follow_up", "approved_text"}
            try:
                proposal = ReplyProposal.model_validate(response.review_reply)
            except ValidationError:
                pass
        if decision == "send_approved_item" and not conflicting_review:
            try:
                action = AutomaticAction.model_validate(response.action)
            except ValidationError:
                pass

    burst = {message_id, *burst_message_ids}
    explicit_review = (
        decision == "human_review" and response.action is None
        and (response.review_reply is None or (proposal is not None and not conflicting_review))
    )
    review_signals = set()
    if explicit_review:
        review_signals = request_signals(state, burst) or {
            (message_id, AssistanceReason.SALESPERSON_REVIEW)
        }
    manual_handoff = isinstance(response, ReplyProposal) and response.kind == "handoff"
    with sessions.begin() as db:
        fresh = (
            on_demand and manual_handoff and version is not None
            and inbox_version(db, **scope, lock=True) == version
        )
        if inbox.customer_turn(db, user_id, conversation_id, message_id) != turn or (
            automatic
            and any(
                inbox.customer_turn(db, user_id, conversation_id, earlier_id) != earlier
                for earlier_id, earlier in zip(burst_message_ids, earlier_messages, strict=True)
            )
        ):
            raise inbox.MessageUnavailable
        if decision in {"consent_withdrawn", "no_reply"}:
            if decision == "no_reply" and (
                response.action is not None or response.review_reply is not None
            ):
                return _handoff()
            result = SuggestedReply(
                suggested_reply=None, supporting_resource_ids=[], human_assistance_required=False
            )
            result._withdrawn = decision == "consent_withdrawn"
            return result
        if decision == "send_catalog_reply":
            if response.review_reply is not None or state.permission("message") is False:
                return _handoff()
            if needs_human_review(state, burst):
                return _handoff(request_signals(state, burst))
            try:
                catalog_action = CatalogAction.model_validate(response.action)
            except ValidationError:
                return _handoff()
            catalog_send = _select_catalog_reply(
                catalog_action, catalog, turn.text, quoted_vehicles, verified_models, excluded_models
            )
            if catalog_send is None:
                return _handoff()
            result = SuggestedReply(
                suggested_reply=catalog_send.text,
                supporting_resource_ids=[],
                human_assistance_required=False,
            )
            result._catalog_send = catalog_send
            return result
        if decision == "send_vehicle_photos":
            try:
                photo_action = VehiclePhotosAction.model_validate(response.action)
            except ValidationError:
                photo_action = None
            vehicle_id = photo_action.vehicle_id if photo_action is not None else None
            reason = "invalid_or_conflicting_action"
            if state.permission("message") is False:
                reason = "consent_withdrawn"
            elif needs_human_review(state, burst):
                reason = "request_requires_human_review"
            elif vehicle_id is not None and response.review_reply is None:
                contextual = contextual_vehicle_evidence(state, message_id, vehicle_id)
                reason = _automatic_vehicle_rejection(
                    vehicle_id, None, turn.text, quoted_vehicles, catalog,
                    verified_models, excluded_models, contextual,
                )
                if any(
                    signal.compared and signal.inbox is not None and signal.inbox.message_id in burst
                    for signal in state.active_signals
                ):
                    reason = "current_vehicle_reference_conflicts"
                if reason is None and vehicle_id not in photo_vehicles:
                    reason = "vehicle_has_no_approved_photos"
                if reason is None:
                    photos = automatic_vehicle_photos(db, user_id, vehicle_id)
                    ids = list(dict.fromkeys(photo.resource_id for photo in photos))
                    photo_resources = {
                        resource.id: resource
                        for resource in ResourceLibrary(db, user_id).recommendation_catalog(
                            storage, limit=len(ids), ids=ids
                        )
                        if resource.vehicle_id == vehicle_id
                    } if ids else {}
                    if not photos:
                        reason = "vehicle_has_no_approved_photos"
                    elif photo_resources.keys() != set(ids):
                        reason = "photo_resources_unavailable"
                    else:
                        result = SuggestedReply(
                            suggested_reply=None,
                            supporting_resource_ids=ids[:MAX_SUPPORTING_RESOURCES],
                            human_assistance_required=False,
                        )
                        result._automatic_photos = tuple(
                            (ItemView.model_validate(photo), photo_resources[photo.resource_id])
                            for photo in photos
                        )
                        result._contextual_vehicle = contextual
                        _log_vehicle_photo_decision(message_id, vehicle_id, None, len(photos))
                        return result
            _log_vehicle_photo_decision(message_id, vehicle_id, reason, 0)
            if reason == "request_requires_human_review":
                return _handoff(request_signals(state, burst))
            if reason == "vehicle_has_no_approved_photos":
                return _handoff({(message_id, AssistanceReason.RESOURCE_UNAVAILABLE)})
            return _handoff()
        if proposal is not None and proposal.kind in {"handoff", "no_reply"}:
            if proposal.kind == "no_reply" and not automatic:
                return SuggestedReply(
                    suggested_reply=None,
                    supporting_resource_ids=[],
                    human_assistance_required=False,
                )
            if manual_handoff:
                signals = request_signals(state, burst) or {
                    (message_id, AssistanceReason.SALESPERSON_REVIEW)
                }
                if fresh:
                    record_locked(db, **scope, signals=signals, latest=True)
                return _handoff(signals)
            return _handoff()

        selected = dict.fromkeys(proposal.supporting_resource_ids if proposal else ())
        reply = proposal.draft if proposal else None
        if proposal and proposal.approved_text_id is not None:
            approved = texts.get(proposal.approved_text_id)
            if approved is None or approved.language != proposal.language:
                return _handoff(review_signals)
            current = lock_shareable_items(db, user_id, (approved.id,), text=True)
            if not current or (current[0].resource_id, current[0].language, current[0].text) != (
                approved.resource_id,
                approved.language,
                approved.text,
            ):
                return _handoff(review_signals)
            selected = {approved.resource_id: None, **selected}
            reply = approved.text

        if not selected.keys() <= resources.keys():
            return _handoff(review_signals)
        ids = list(selected)[:MAX_SUPPORTING_RESOURCES]
        if ids:
            current_resources = {
                item.id: item
                for item in ResourceLibrary(db, user_id).recommendation_catalog(
                    storage, limit=len(ids), ids=ids
                )
            }
            if any(
                current_resources.get(resource_id) != resources[resource_id] for resource_id in ids
            ):
                return _handoff(review_signals)

    item = None
    reason = "invalid_or_conflicting_action"
    contextual = None
    permission = state.permission("message") if automatic else None
    if permission is False:
        reason = "consent_withdrawn"
    elif action is not None and needs_human_review(state, {message_id, *burst_message_ids}):
        reason = "request_requires_human_review"
    elif action is not None:
        if action.vehicle_id is not None:
            contextual = contextual_vehicle_evidence(state, message_id, action.vehicle_id)
        item, reason = _select_automatic_item(
            action, items, resources, turn.text, quoted_vehicles,
            catalog, verified_models, excluded_models, contextual,
        )
        if (
            item is not None
            and proposal is not None
            and (
                proposal.language != action.language
                or (proposal.approved_text_id is not None and proposal.approved_text_id != item.id)
                or (ids and ids != [item.resource_id])
            )
        ):
            item = None
            reason = "review_reply_conflicts_with_approved_item"
    if item is not None and proposal is None:
        reply = item.text
        ids = [item.resource_id]
    if automatic and decision == "send_approved_item":
        logger.info(
            "automatic_item_decision %s",
            json.dumps({
                "source_message_id": str(message_id),
                "decision": decision,
                "outcome": "eligible_for_dispatch" if item is not None else "human_review",
                "reason": reason,
                "item_id": str(action.item_id) if action is not None else None,
                "vehicle_id": str(action.vehicle_id) if action and action.vehicle_id else None,
                "use": action.use if action is not None else None,
                "vehicle_evidence_source": (
                    "verified_v2_history" if item is not None and contextual is not None
                    else "current_context" if item is not None and action and action.vehicle_id
                    else None
                ),
            }),
        )
    result = SuggestedReply(
        suggested_reply=reply,
        supporting_resource_ids=ids,
        human_assistance_required=automatic and item is None,
    )
    if review_signals:
        result._assistance = review_signals
    elif reason == "request_requires_human_review":
        result._assistance = request_signals(state, burst)
    if item is not None:
        result._automatic_item = item
        result._automatic_resource = resources[item.resource_id]
        result._contextual_vehicle = contextual
    return result


def _log_vehicle_photo_decision(
    message_id: UUID, vehicle_id: UUID | None, reason: str | None, photo_count: int,
) -> None:
    logger.info(
        "automatic_vehicle_photos_decision %s",
        json.dumps({
            "source_message_id": str(message_id),
            "outcome": "human_review" if reason else "eligible_for_dispatch",
            "reason": reason,
            "vehicle_id": str(vehicle_id) if vehicle_id else None,
            "photo_count": photo_count,
        }),
    )
