from uuid import UUID

from sqlalchemy import bindparam, func, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from app.commercial.models import PROJECTION_FORMAT, CommercialProjection
from app.conversations.models import Conversation


def seed_missing(db: Session, limit: int, owner: UUID | None) -> None:
    stored = select(CommercialProjection.conversation_id).where(
        CommercialProjection.user_id == Conversation.user_id,
        CommercialProjection.conversation_id == Conversation.id,
    )
    missing = select(
        Conversation.user_id, Conversation.id, func.gen_random_uuid(), func.clock_timestamp(),
    ).where(~stored.exists())
    if owner is not None:
        missing = missing.where(Conversation.user_id == owner)
    missing = (
        missing.order_by(Conversation.user_id, Conversation.id).limit(limit)
        .with_for_update(read=True, key_share=True, skip_locked=True, of=Conversation)
    )
    db.execute(insert(CommercialProjection).from_select(
        ["user_id", "conversation_id", "generation", "refresh_after"], missing
    ).on_conflict_do_nothing())


def pending(
    db: Session, limit: int, owner: UUID | None, conversation_id: UUID | None,
) -> list[tuple[UUID, UUID, UUID]]:
    p = CommercialProjection
    statement = select(p.user_id, p.conversation_id, p.generation).where(
        or_(p.format.is_(None), p.format <= PROJECTION_FORMAT),
        or_(
            p.refresh_after <= func.clock_timestamp(),
            p.refresh_after.is_(None) & (p.format.is_distinct_from(PROJECTION_FORMAT)),
        ),
    )
    if owner is not None:
        statement = statement.where(p.user_id == owner)
    if conversation_id is not None:
        statement = statement.where(p.conversation_id == conversation_id)
    return list(db.execute(
        statement.order_by(p.refresh_after.asc().nulls_first(), p.user_id, p.conversation_id)
        .limit(limit)
    ).tuples())


# Compare-and-swap in a fresh transaction. A concurrent source commit or a deleted row cannot
# be overwritten by a replay from an earlier snapshot. Successful and failed jobs are idempotent.
PUBLISH = text("""
    WITH ready AS MATERIALIZED (
        SELECT job.user_id, job.conversation_id, job.generation, job.payload
        FROM jsonb_to_recordset(:jobs) AS job(
            user_id uuid, conversation_id uuid, generation uuid, payload jsonb
        )
        JOIN commercial_projections p
          ON (p.user_id, p.conversation_id, p.generation) =
             (job.user_id, job.conversation_id, job.generation)
        WHERE (p.built_generation IS DISTINCT FROM p.generation OR p.format IS DISTINCT FROM :format)
          AND (p.format IS NULL OR p.format <= :format)
        ORDER BY p.user_id, p.conversation_id
        FOR UPDATE OF p SKIP LOCKED
    )
    UPDATE commercial_projections p
    SET built_generation = CASE WHEN job.payload IS NULL THEN p.built_generation
                                ELSE job.generation END,
        format = CASE WHEN job.payload IS NULL THEN p.format ELSE :format END,
        payload = COALESCE(job.payload, p.payload),
        refresh_after = CASE WHEN job.payload IS NULL THEN clock_timestamp() + interval '60 seconds'
                             ELSE NULL END
    FROM ready job
    WHERE (p.user_id, p.conversation_id, p.generation) =
          (job.user_id, job.conversation_id, job.generation)
""").bindparams(bindparam("jobs", type_=JSONB))


def enqueue(db: Session, owner: UUID, conversation_id: UUID) -> bool:
    statement = insert(CommercialProjection).from_select(
        ["user_id", "conversation_id", "generation", "refresh_after"],
        select(
            Conversation.user_id, Conversation.id, func.gen_random_uuid(), func.clock_timestamp(),
        ).where(Conversation.user_id == owner, Conversation.id == conversation_id)
        .with_for_update(read=True, key_share=True, of=Conversation),
    )
    return db.execute(statement.on_conflict_do_update(
        index_elements=[CommercialProjection.user_id, CommercialProjection.conversation_id],
        set_={
            "generation": statement.excluded.generation,
            "refresh_after": statement.excluded.refresh_after,
        },
    ).returning(CommercialProjection.conversation_id)).scalar_one_or_none() is not None
