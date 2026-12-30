import json
from dataclasses import asdict, dataclass
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.views import vehicle_context
from app.reply_suggestions.prompts import SUGGEST_REPLY
from app.reply_suggestions.schemas import (
    MAX_APPROVED_CHARS,
    MAX_SUPPORTING_RESOURCES,
    ReplyProposal,
    SuggestedReply,
)
from app.resource_library.queries import approved_text_items, lock_shareable_items
from app.resource_library.service import ResourceLibrary
from app.resource_recommendations import queries as inbox
from app.whatsapp.media import MediaStorage

RESOURCE_LIMIT = 32
APPROVED_TEXT_LIMIT = 36
MAX_OUTPUT_BYTES = 4_096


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


def _parse(raw: str) -> ReplyProposal:
    try:
        if len(raw.encode()) > MAX_OUTPUT_BYTES:
            raise ValueError("Oversized JSON.")
        return ReplyProposal.model_validate(json.loads(raw, object_pairs_hook=_unique_keys))
    except (ValueError, RecursionError):
        raise ExtractionError("Invalid reply completion.") from None


def _handoff() -> SuggestedReply:
    return SuggestedReply(
        suggested_reply=None, supporting_resource_ids=[], human_assistance_required=True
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
) -> SuggestedReply:
    intelligence = PersistentConversationAnalysis(
        sessions, user_id=user_id, conversation_id=conversation_id
    )
    with sessions.begin() as db:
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
    customer_message: dict[str, object] = {"source": turn.source, "text": turn.text}
    sent = context.get("previously_sent")
    if isinstance(sent, list):
        quoted_resources = [reference for reference in sent if reference.get("quoted")]
        if quoted_resources:
            customer_message["quoted_resources"] = quoted_resources
    context.update(
        customer_message=customer_message,
        verified_intelligence=vehicle_context(state),
        resources=[resource.model_dump(mode="json") for resource in resources.values()],
        approved_texts=[text.prompt_data() for text in texts.values()],
    )
    if guidance:
        # Keep the shared guidance before per-customer data for prefix caching.
        context = {"guidance": guidance, **context}

    completion = provider.complete_json(SUGGEST_REPLY, context, max_tokens=512, thinking="disabled")
    proposal = _parse(completion.raw_json)

    with sessions.begin() as db:
        if inbox.customer_turn(db, user_id, conversation_id, message_id) != turn:
            raise inbox.MessageUnavailable
        if proposal.kind == "handoff":
            return _handoff()
        if proposal.kind == "no_reply":
            return SuggestedReply(
                suggested_reply=None, supporting_resource_ids=[], human_assistance_required=False
            )

        selected = dict.fromkeys(proposal.supporting_resource_ids)
        reply = proposal.draft
        if proposal.approved_text_id is not None:
            approved = texts.get(proposal.approved_text_id)
            if approved is None or approved.language != proposal.language:
                return _handoff()
            current = lock_shareable_items(db, user_id, (approved.id,), text=True)
            if not current or (current[0].resource_id, current[0].language, current[0].text) != (
                approved.resource_id,
                approved.language,
                approved.text,
            ):
                return _handoff()
            selected = {approved.resource_id: None, **selected}
            reply = approved.text

        if not selected.keys() <= resources.keys():
            return _handoff()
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
                return _handoff()

    return SuggestedReply(
        suggested_reply=reply, supporting_resource_ids=ids, human_assistance_required=False
    )
