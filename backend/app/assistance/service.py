from collections.abc import Collection
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.assistance import queries
from app.assistance.models import AssistanceResolution, AssistanceTrigger, ConversationAssistance
from app.assistance.schemas import AssistanceDetails, AssistanceSignal


class AssistanceNotFound(Exception):
    pass


class StaleAssistanceRevision(Exception):
    pass


def record_locked(
    db: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    signals: Collection[AssistanceSignal],
    latest: bool = False,
) -> None:
    """Append new reasons while holding the conversation lock, shared with resolution."""
    if not signals:
        return
    owned = queries.unanswered_sources(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        message_ids={source for source, _ in signals},
        latest=latest,
    )
    if not owned:
        return
    candidates = {(source, reason) for source, reason in signals if source in owned}
    state = db.get(ConversationAssistance, (user_id, conversation_id))
    if state is None:
        additions = candidates
    else:
        existing = queries.previous_triggers(
            db, user_id=user_id, conversation_id=conversation_id, message_ids=owned
        )
        handled = {
            source
            for source, _, revision in existing
            if state.resolved_at is not None or revision < state.opened_revision
        }
        seen = {(source, reason) for source, reason, _ in existing}
        additions = {
            (source, reason)
            for source, reason in candidates
            if source not in handled and (source, reason) not in seen
        }
    if not additions:
        return

    now = datetime.now(UTC)
    if state is None:
        state = ConversationAssistance(
            user_id=user_id,
            conversation_id=conversation_id,
            revision=1,
            opened_revision=1,
            opened_at=now,
        )
        db.add(state)
        db.flush()
    else:
        state.revision += 1
        if state.resolved_at is not None:
            state.opened_revision = state.revision
            state.opened_at = now
            state.resolved_at = state.resolved_by = None
    db.add_all(
        AssistanceTrigger(
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=source,
            reason=reason.value,
            revision=state.revision,
            created_at=now,
        )
        for source, reason in sorted(additions)
    )
    queries.notify_assistance(db, state)


def resolve_assistance(
    db: Session, *, user_id: UUID, conversation_id: UUID, revision: int
) -> AssistanceDetails:
    with db.begin():
        version = queries.inbox_version(
            db, user_id=user_id, conversation_id=conversation_id, lock=True
        )
        if version is None:
            raise AssistanceNotFound
        state = db.get(ConversationAssistance, (user_id, conversation_id))
        if state is None:
            raise AssistanceNotFound
        valid_revisions = {state.revision}
        if state.resolved_at is not None:
            valid_revisions.add(state.revision - 1)  # A repeat of this resolution is idempotent.
        if revision not in valid_revisions:
            raise StaleAssistanceRevision
        if state.resolved_at is None:
            state.revision += 1
            state.resolved_by = user_id
            state.resolved_at = datetime.now(UTC)
            db.add(
                AssistanceResolution(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    revision=state.revision,
                    opened_revision=state.opened_revision,
                    resolved_at=state.resolved_at,
                    resolved_by=user_id,
                )
            )
            queries.notify_assistance(db, state)
        triggers = db.scalar(
            queries.episode_triggers(user_id, conversation_id, state.opened_revision)
        )
        return AssistanceDetails(
            status="resolved",
            revision=state.revision,
            opened_at=state.opened_at,
            resolved_at=state.resolved_at,
            resolved_by=state.resolved_by,
            triggers=triggers or [],
        )
