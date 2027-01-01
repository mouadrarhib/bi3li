from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from logging import getLogger
from time import perf_counter
from uuid import UUID, uuid4, uuid5

from sqlalchemy.orm import Session, sessionmaker

from app.ai_admin.service import allow_automatic_dispatch
from app.conversations.queries import lock_inbound_version
from app.conversations.service import (
    AutomaticDispatchBlocked,
    ConversationNotFound,
    IdempotencyConflict,
    MessagingWindowClosed,
    OutdatedReply,
    OutgoingMessageForbidden,
    send_resource_attachment,
    send_text,
)
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.operations.dispatch import RecoveryDispatchBlocked
from app.reply_suggestions import automatic_queries as queries
from app.reply_suggestions.production import production_ai_ready
from app.reply_suggestions.schemas import SuggestedReply
from app.reply_suggestions.service import contextual_vehicle_evidence, needs_human_review
from app.resource_library.queries import catalog_vehicles, lock_shareable_items
from app.resource_library.schemas import CatalogResource, ItemView
from app.resource_library.service import LibraryNotFound, ResourceLibrary
from app.whatsapp.automatic_target import AutomaticSettings, GoWAAutomaticTarget
from app.whatsapp.media import InvalidMedia, MediaStorage
from app.whatsapp.provider import MessagingProvider

logger = getLogger("uvicorn.error.bi3li.automatic_sending")


@dataclass(frozen=True)
class AutomaticCandidate:
    user_id: UUID
    conversation_id: UUID
    messages: tuple[UUID, ...]
    generation: int
    read_version: int
    started: datetime
    ai_queued_at: datetime | None = None


def prepared_activation(
    sessions: sessionmaker[Session],
    settings: AutomaticSettings,
    *,
    user_id: UUID,
    conversation_id: UUID,
) -> datetime | None:
    with sessions.begin() as db:
        started = queries.activation(db, user_id, settings)
        if started:
            production = isinstance(settings, GoWAAutomaticTarget) and settings.production
            if production and not production_ai_ready(db, user_id):
                return None
            if queries.matches_automatic_target(db, user_id, conversation_id, settings):
                return started
            logger.info(
                "automatic_send conversation_id=%s outcome=unauthorized_target", conversation_id
            )
    return None


def record_withdrawal(
    sessions: sessionmaker[Session], user_id: UUID, conversation_id: UUID
) -> None:
    with sessions.begin() as db:
        queries.record_withdrawal(db, user_id, conversation_id)


def send_prepared(
    sessions: sessionmaker[Session],
    client: MessagingProvider | None,
    settings: AutomaticSettings,
    storage: MediaStorage,
    candidate: AutomaticCandidate,
    result: SuggestedReply,
    *,
    approved_batch: Callable[[Session, UUID], None] | None = None,
    reservation_key: UUID | None = None,
) -> str | None:
    user_id, conversation_id = candidate.user_id, candidate.conversation_id
    source_id = candidate.messages[-1]
    started = perf_counter()
    scope = {"user_id": user_id, "conversation_id": conversation_id}
    reservation = reservation_key or uuid4()
    item, resource = result._automatic_item, result._automatic_resource
    photos = result._automatic_photos
    catalog_send = result._catalog_send
    production = isinstance(settings, GoWAAutomaticTarget) and settings.production
    if production and approved_batch is not None:
        return
    with sessions.begin() as db:
        if isinstance(settings, GoWAAutomaticTarget) and candidate.ai_queued_at is None:
            return
        if candidate.ai_queued_at is not None and not allow_automatic_dispatch(
            db, user_id, candidate.ai_queued_at
        ):
            return
        if production and not production_ai_ready(db, user_id):
            return
        if queries.activation(db, user_id, settings) != candidate.started:
            logger.info("automatic_send source_message_id=%s outcome=stopped", source_id)
            return
        if not queries.reserve_activity(db, user_id, conversation_id, source_id, reservation):
            logger.info("automatic_send source_message_id=%s outcome=already_reserved", source_id)
            return

    intelligence = PersistentConversationAnalysis(sessions, **scope)

    def guard(
        db: Session,
        dispatching: bool,
        *,
        current_item: ItemView | None,
        current_resource: CatalogResource | None,
        item_key: UUID,
    ) -> None:
        # Same lock order as webhook intake: contact, conversation, then account settings.
        contact = queries.lock_contact(db, user_id, conversation_id)
        if contact is None or contact.auto_send_withdrawn_at is not None:
            raise AutomaticDispatchBlocked("consent_withdrawn")
        if lock_inbound_version(db, **scope) != candidate.read_version:
            raise AutomaticDispatchBlocked("outdated")
        if candidate.ai_queued_at is not None and not allow_automatic_dispatch(
            db, user_id, candidate.ai_queued_at
        ):
            raise AutomaticDispatchBlocked("stopped")
        if production and not production_ai_ready(db, user_id):
            raise AutomaticDispatchBlocked("stopped")
        if not queries.matches_automatic_target(db, user_id, conversation_id, settings):
            raise AutomaticDispatchBlocked("unauthorized")
        if approved_batch is not None:
            approved_batch(db, reservation)
        elif not queries.generation_is_current(db, user_id, conversation_id, candidate.generation):
            raise AutomaticDispatchBlocked("outdated")
        if not queries.source_is_current(
            db, user_id, conversation_id, source_id, candidate.started, reservation,
            **({"batch_source": True} if approved_batch is not None else {}),
            **({"production": True} if production else {}),
        ):
            raise AutomaticDispatchBlocked("outdated")
        if not dispatching and not queries.covers_unanswered_burst(
            db, user_id, conversation_id, candidate.messages
        ):
            raise AutomaticDispatchBlocked("human_review")
        if queries.earlier_delivery_blocked(db, user_id, candidate.started, except_id=reservation):
            raise AutomaticDispatchBlocked("delivery_blocked")
        if photos and queries.gallery_delivery_blocked(db, reservation, item_key):
            raise AutomaticDispatchBlocked("delivery_blocked")
        if result.human_assistance_required or (production and result._assistance) or (
            catalog_send is None and (current_item is None or current_resource is None)
        ):
            raise AutomaticDispatchBlocked("human_review")
        # Check the latest evidence and exact approved item again after any media upload.
        # The conversation lock also serializes customer intelligence ledger writes.
        state = intelligence.state_in_transaction(db)
        if state.permission("message") is False:
            raise AutomaticDispatchBlocked("consent_withdrawn")
        consent = state.directives.get("message") or state.directives.get("all")
        # Keep checking turns handled during the pilot even when there has never been
        # an opt-in. Include the entire current burst, which can predate activation.
        anchor = consent.inbox if consent is not None else None
        if not queries.reviewed_since_inbound(
            db,
            user_id,
            conversation_id,
            anchor.message_id if anchor is not None else candidate.messages[0],
            pilot_started=None if anchor is not None else candidate.started,
        ):
            raise AutomaticDispatchBlocked("evidence_unresolved")
        if needs_human_review(state, set(candidate.messages)):
            raise AutomaticDispatchBlocked("human_review")
        contextual = result._contextual_vehicle
        if contextual is not None:
            if contextual_vehicle_evidence(
                state, source_id, contextual.vehicle_id
            ) != contextual:
                logger.info(
                    "automatic_send source_message_id=%s reason=contextual_vehicle_evidence_changed",
                    source_id,
                )
                raise AutomaticDispatchBlocked("evidence_unresolved")
            if not queries.reviewed_since_inbound(
                db, user_id, conversation_id, contextual.selection_message_id
            ):
                logger.info(
                    "automatic_send source_message_id=%s reason=historical_receipt_unresolved",
                    source_id,
                )
                raise AutomaticDispatchBlocked("evidence_unresolved")
        if catalog_send is not None:
            ids = tuple(vehicle.id for vehicle in catalog_send.vehicles)
            current_catalog = catalog_vehicles(db, user_id, ids=ids)
            if tuple(current_catalog.get(vehicle_id) for vehicle_id in ids) != catalog_send.vehicles:
                raise AutomaticDispatchBlocked("catalog_changed")
        else:
            assert current_item is not None and current_resource is not None
            current = lock_shareable_items(
                db, user_id, (current_item.id,), text=current_item.kind == "text"
            )
            if not current or ItemView.model_validate(current[0]) != current_item:
                raise AutomaticDispatchBlocked("approval_changed")
            if ResourceLibrary(db, user_id).recommendation_catalog(
                storage, limit=1, ids=[current_resource.id]
            ) != [current_resource]:
                if current_item.kind != "text":
                    raise AutomaticDispatchBlocked("failed")
                raise AutomaticDispatchBlocked("approval_changed")
        if queries.activation(db, user_id, settings, lock=True) != candidate.started:
            raise AutomaticDispatchBlocked("stopped")

    outcome = "human_review"
    if result._withdrawn:
        outcome = "consent_withdrawn"
    else:
        try:
            with sessions() as db:
                kwargs = {
                    **scope,
                    "key": reservation,
                    "expected_read_version": candidate.read_version,
                    "dispatch_guard": partial(
                        guard, current_item=item, current_resource=resource, item_key=reservation
                    ),
                }
                if photos:
                    for photo, photo_resource in photos:
                        key = uuid5(reservation, str(photo.id))
                        sent, created = send_resource_attachment(
                            db, client, settings, storage,
                            **scope,
                            key=key,
                            expected_read_version=candidate.read_version,
                            dispatch_guard=partial(
                                guard, current_item=photo, current_resource=photo_resource,
                                item_key=key,
                            ),
                            item_id=photo.id,
                            automatic_send_id=reservation,
                        )
                        outcome = _delivery_outcome(sent.status) if created else "uncertain"
                        if outcome != "submitted":
                            break
                elif catalog_send is not None:
                    sent, _ = send_text(db, client, settings, **kwargs, content=catalog_send.text)
                    outcome = _delivery_outcome(sent.status)
                elif item is None:
                    # Record the skipped decision without making a transport request.
                    with db.begin():
                        guard(
                            db, False, current_item=None, current_resource=None, item_key=reservation
                        )
                elif item.kind == "text":
                    sent, _ = send_text(
                        db,
                        client,
                        settings,
                        **kwargs,
                        content=item.text or "",
                        resource_item_ids=(item.id,),
                    )
                    outcome = _delivery_outcome(sent.status)
                else:
                    sent, _ = send_resource_attachment(
                        db,
                        client,
                        settings,
                        storage,
                        **kwargs,
                        item_id=item.id,
                    )
                    outcome = _delivery_outcome(sent.status)
        except RecoveryDispatchBlocked:
            outcome = "stopped"
        except AutomaticDispatchBlocked as error:
            outcome = str(error)
        except (
            OutdatedReply,
            MessagingWindowClosed,
            ConversationNotFound,
            OutgoingMessageForbidden,
        ):
            outcome = "outdated"
        except (LibraryNotFound, OSError, InvalidMedia):
            outcome = "failed"
        except IdempotencyConflict:
            outcome = "uncertain"
    with sessions.begin() as db:
        queries.finish_activity(db, user_id, reservation, outcome, candidate.started)
    logger.info(
        "automatic_send conversation_id=%s source_message_id=%s outcome=%s duration_ms=%.0f",
        conversation_id, source_id, outcome, (perf_counter() - started) * 1000,
    )
    return outcome


def _delivery_outcome(status: str) -> str:
    if status == "failed":
        return "failed"
    if status in ("sent", "delivered", "read"):
        return "submitted"
    return "uncertain"
