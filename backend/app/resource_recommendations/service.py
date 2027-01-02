import json
import re
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import ai_scope
from app.assistance.queries import inbox_version
from app.assistance.schemas import AssistanceReason
from app.assistance.service import record_locked
from app.customer_intelligence.assistance import request_signals
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.provider import Completion, ExtractionError
from app.customer_intelligence.views import (
    catalog_exclusions_for_message,
    catalog_ids_for_message,
    vehicle_context,
)
from app.resource_library.queries import catalog_vehicles, owned_vehicle
from app.resource_library.schemas import CatalogResource
from app.resource_library.service import ResourceLibrary
from app.resource_library.vehicle_resolution import catalog_matches, reference_matches
from app.resource_recommendations import queries
from app.resource_recommendations.prompts import RECOMMEND_RESOURCES
from app.resource_recommendations.schemas import (
    RecommendationProposal,
    RequestedItem,
    ResourceRecommendation,
)
from app.whatsapp.media import MediaStorage

CATALOG_LIMIT = 60
MAX_OUTPUT_BYTES = 4_096


_REJECTED_MODEL = re.compile(
    r"^\s*(?:non\s+pas|pas|not)\s+(?:(?:la|le|les|the)\s+)?([^,;.!?]+)[,;.!?]\s*",
    re.IGNORECASE,
)

class RecommendationProvider(Protocol):
    def complete_json(
        self,
        prompt: str,
        context: dict[str, object],
        *,
        max_tokens: int,
        thinking: Literal["disabled"],
    ) -> Completion: ...


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys.")
    return result


def _parse(raw: str) -> RecommendationProposal:
    try:
        if len(raw.encode()) > MAX_OUTPUT_BYTES:
            raise ValueError("Oversized JSON.")
        return RecommendationProposal.model_validate(
            json.loads(raw, object_pairs_hook=_unique_keys)
        )
    except (ValueError, RecursionError):
        raise ExtractionError("Invalid recommendation completion.") from None


def recommend_resources(
    sessions: sessionmaker[Session],
    provider: RecommendationProvider,
    storage: MediaStorage,
    *,
    user_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    on_demand: bool = False,
) -> ResourceRecommendation:
    scope = {"user_id": user_id, "conversation_id": conversation_id}
    intelligence = PersistentConversationAnalysis(
        sessions, user_id=user_id, conversation_id=conversation_id
    )
    with sessions.begin() as db:
        version = inbox_version(db, **scope) if on_demand else None
        turn = queries.customer_turn(db, user_id, conversation_id, message_id)
        context = queries.conversation_context(db, user_id, conversation_id, turn)
        state = intelligence.state_through(db, turn.timestamp, message_id)
        catalog = ResourceLibrary(db, user_id).recommendation_catalog(storage, limit=CATALOG_LIMIT)
        vehicles = catalog_vehicles(db, user_id)
    context.update(
        customer_message={"source": turn.source, "text": turn.text},
        verified_intelligence=vehicle_context(state),
        resources=[entry.model_dump(mode="json") for entry in catalog],
        vehicle_catalog=[entry.model_dump(mode="json") for entry in vehicles.values()],
    )

    with ai_scope(user_id, "resource_recommendation"):
        completion = provider.complete_json(
            RECOMMEND_RESOURCES, context, max_tokens=1024, thinking="disabled"
        )
    proposal = _parse(completion.raw_json)
    result = ResourceRecommendation(
        intent=proposal.intent,
        vehicle_id=proposal.vehicle_id,
        human_assistance_required=proposal.human_assistance_required,
        recommended_resource_ids=[],
    )
    offered = {entry.id: entry for entry in catalog}
    vehicle_id = result.vehicle_id
    requested_items = proposal.requested_items
    if result.intent in {"ambiguous", "vehicle_comparison"} or vehicle_id not in vehicles:
        result.vehicle_id = None
    elif vehicle_id is not None:
        quoted_names = {
            entry["vehicle"] for entry in context.get("previously_sent", []) if entry.get("quoted")
        }
        verified = catalog_ids_for_message(state, message_id)
        evidence_text = turn.text
        rejected = _REJECTED_MODEL.match(turn.text)
        if rejected is not None:
            rejected_label = " ".join(rejected[1].casefold().split())
            rejected_ids = {
                vehicle.id for vehicle in vehicles.values()
                if rejected_label in {vehicle.name.casefold(), vehicle.model.casefold()}
            }
            remaining_text = turn.text[rejected.end():]
            if len(rejected_ids) == 1 and catalog_matches(remaining_text, vehicles) - rejected_ids:
                # Check the cited model in the affirmative part of the correction.
                evidence_text = remaining_text
        if not reference_matches(
            vehicle_id,
            proposal.vehicle_evidence,
            evidence_text,
            vehicles,
            verified=verified,
            excluded=catalog_exclusions_for_message(state, message_id),
            quoted=frozenset(entry.id for entry in vehicles.values() if entry.name in quoted_names),
            allow_semantic=True,
            allow_implicit=bool(
                context.get("earlier_turns") or context.get("older_anchors") or quoted_names
                or "vehicle_evidence" not in proposal.model_fields_set
            ),
        ):
            result.vehicle_id = None
            requested_items = []
            if result.intent != "human_assistance":
                result.intent = "ambiguous"

    with sessions.begin() as db:
        fresh = (
            result.intent == "human_assistance" and version is not None
            and inbox_version(db, **scope, lock=True) == version
        )
        if queries.customer_turn(db, user_id, conversation_id, message_id) != turn:
            raise queries.MessageUnavailable
        if result.vehicle_id is not None:
            vehicle = owned_vehicle(db, user_id, result.vehicle_id)
            if vehicle is None or vehicle.archived:
                result.vehicle_id = None

        selected: dict[UUID, None] = {}
        for item in requested_items:
            for candidate in item.candidate_resource_ids:
                if candidate in offered and _compatible(result, item, offered[candidate]):
                    selected[candidate] = None
                    break
        available = (
            {
                entry.id
                for entry in ResourceLibrary(db, user_id).recommendation_catalog(
                    storage, limit=len(selected), ids=list(selected)
                )
                if entry == offered.get(entry.id)
            }
            if selected
            else set()
        )
        if fresh:
            record_locked(
                db, **scope, signals=request_signals(state, {message_id}) or {
                    (message_id, AssistanceReason.SALESPERSON_REVIEW)
                }, latest=True,
            )
    # Revalidation can remove a choice. A lower-ranked alternative has not been
    # verified to cover the same specific content as the chosen resource.
    result.recommended_resource_ids = [
        resource_id for resource_id in selected if resource_id in available
    ]
    if result.intent in {"ambiguous", "human_assistance"}:
        result.human_assistance_required = True
    return result


def _compatible(
    result: ResourceRecommendation, item: RequestedItem, entry: CatalogResource
) -> bool:
    if result.intent in {"ambiguous", "other"}:
        return False
    return (
        (entry.vehicle_id is None or entry.vehicle_id == item.vehicle_id)
        and (item.vehicle_id is None or result.intent == "vehicle_comparison"
             or item.vehicle_id == result.vehicle_id)
        and (item.format is None or item.format in entry.formats)
    )
