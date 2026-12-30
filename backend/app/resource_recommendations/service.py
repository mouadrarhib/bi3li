import json
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.provider import Completion, ExtractionError
from app.customer_intelligence.state import CustomerState
from app.resource_library.queries import owned_vehicle
from app.resource_library.schemas import CatalogResource
from app.resource_library.service import ResourceLibrary
from app.resource_recommendations import queries
from app.resource_recommendations.prompts import RECOMMEND_RESOURCES
from app.resource_recommendations.schemas import MAX_RECOMMENDATIONS, ResourceRecommendation
from app.whatsapp.media import MediaStorage

CATALOG_LIMIT = 60
MAX_OUTPUT_BYTES = 4_096


class RecommendationProvider(Protocol):
    def complete_json(
        self,
        prompt: str,
        context: dict[str, object],
        *,
        max_tokens: int,
        thinking: Literal["disabled"],
    ) -> Completion: ...


def _intelligence_context(state: CustomerState) -> dict[str, object]:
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


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys.")
    return result


def _parse(raw: str) -> ResourceRecommendation:
    try:
        if len(raw.encode()) > MAX_OUTPUT_BYTES:
            raise ValueError("Oversized JSON.")
        return ResourceRecommendation.model_validate(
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
) -> ResourceRecommendation:
    intelligence = PersistentConversationAnalysis(
        sessions, user_id=user_id, conversation_id=conversation_id
    )
    with sessions.begin() as db:
        turn = queries.customer_turn(db, user_id, conversation_id, message_id)
        context = queries.conversation_context(db, user_id, conversation_id, turn)
        state = intelligence.state_through(db, turn.timestamp, message_id)
        catalog = ResourceLibrary(db, user_id).recommendation_catalog(storage, limit=CATALOG_LIMIT)
    context.update(
        customer_message={"source": turn.source, "text": turn.text},
        verified_intelligence=_intelligence_context(state),
        resources=[entry.model_dump(mode="json") for entry in catalog],
    )

    completion = provider.complete_json(
        RECOMMEND_RESOURCES, context, max_tokens=512, thinking="disabled"
    )
    result = _parse(completion.raw_json)
    offered = {entry.id: entry for entry in catalog}
    offered_vehicles = {entry.vehicle_id for entry in catalog}
    vehicle_id = result.vehicle_id
    if result.intent in {"ambiguous", "vehicle_comparison"} or vehicle_id not in offered_vehicles:
        result.vehicle_id = None

    with sessions.begin() as db:
        if queries.customer_turn(db, user_id, conversation_id, message_id) != turn:
            raise queries.MessageUnavailable
        if result.vehicle_id is not None:
            vehicle = owned_vehicle(db, user_id, result.vehicle_id)
            if vehicle is None or vehicle.archived:
                result.vehicle_id = None

        selected = [
            resource_id
            for resource_id in dict.fromkeys(result.recommended_resource_ids)
            if resource_id in offered and _compatible(result, offered[resource_id])
        ]
        available = (
            {
                entry.id
                for entry in ResourceLibrary(db, user_id).recommendation_catalog(
                    storage, limit=MAX_RECOMMENDATIONS, ids=selected
                )
                if entry == offered.get(entry.id)
            }
            if selected
            else set()
        )
    result.recommended_resource_ids = [
        resource_id for resource_id in selected if resource_id in available
    ]
    if result.intent in {"ambiguous", "human_assistance"}:
        result.human_assistance_required = True
    return result


def _compatible(result: ResourceRecommendation, entry: CatalogResource) -> bool:
    if result.intent in {"ambiguous", "other"}:
        return False
    return (
        entry.vehicle_id is None
        or result.intent == "vehicle_comparison"
        or entry.vehicle_id == result.vehicle_id
    )
