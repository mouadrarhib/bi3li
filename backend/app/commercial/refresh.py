"""Bounded, restart-safe projection refresh. The replay never writes authoritative rows."""

from argparse import ArgumentParser
from itertools import groupby
from logging import getLogger
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.commercial.models import PROJECTION_FORMAT
from app.commercial.projection import build_fiche_facts
from app.commercial.refresh_queries import PUBLISH, enqueue, pending, seed_missing
from app.customer_intelligence.queries import load_fiche_entries
from app.db.session import get_session_factory

logger = getLogger(__name__)
BATCH_SIZE = 50


def refresh_batch(
    sessions: sessionmaker[Session], *, limit: int = BATCH_SIZE, owner: UUID | None = None,
    conversation_id: UUID | None = None,
) -> int:
    if not 1 <= limit <= 200:
        raise ValueError("Commercial projection batch size must be between 1 and 200.")
    if conversation_id is not None and owner is None:
        raise ValueError("Refreshing a specific conversation requires its owner.")
    if conversation_id is None:
        with sessions.begin() as db:
            seed_missing(db, limit, owner)

    jobs = []
    failures = 0
    with sessions.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        # Limit duplicate replay across app processes. No source writes take this lock.
        if not db.execute(text("SELECT pg_try_advisory_xact_lock(642038, 1)")).scalar_one():
            return 0
        selected = sorted(pending(db, limit, owner, conversation_id))
        for user_id, rows in groupby(selected, key=lambda row: row[0]):
            batch = list(rows)
            entries = load_fiche_entries(
                db, user_id=user_id, conversation_ids=[row[1] for row in batch],
            )
            by_conversation = {
                key: list(group)
                for key, group in groupby(entries, key=lambda row: row.conversation_id)
            }
            for _, selected_id, generation in batch:
                try:
                    payload = build_fiche_facts(
                        selected_id, by_conversation.get(selected_id, ()),
                    ).model_dump(mode="json")
                except (ValueError, LookupError):
                    payload = None
                    failures += 1
                jobs.append({
                    "user_id": str(user_id), "conversation_id": str(selected_id),
                    "generation": str(generation), "payload": payload,
                })
    if jobs:
        with sessions.begin() as db:
            db.execute(PUBLISH, {"jobs": jobs, "format": PROJECTION_FORMAT})
    if failures:
        logger.warning("%d commercial projections could not be rebuilt; retry deferred.", failures)
    return len(jobs)


def main() -> None:
    parser = ArgumentParser(description="Process bounded commercial projection batches.")
    parser.add_argument("--batch-size", type=int, choices=range(1, 201), default=BATCH_SIZE,
                        metavar="1–200")
    parser.add_argument("--max-batches", type=int, default=20)
    parser.add_argument("--owner", type=UUID)
    parser.add_argument("--rebuild-conversation", type=UUID)
    args = parser.parse_args()
    if args.max_batches < 1:
        parser.error("--max-batches must be positive.")
    if args.rebuild_conversation and args.owner is None:
        parser.error("--rebuild-conversation requires --owner.")
    sessions = get_session_factory()
    if args.rebuild_conversation:
        with sessions.begin() as db:
            if not enqueue(db, args.owner, args.rebuild_conversation):
                parser.error("Conversation not found for the specified owner.")
    attempted = 0
    for _ in range(args.max_batches):
        count = refresh_batch(
            sessions, limit=args.batch_size, owner=args.owner,
            conversation_id=args.rebuild_conversation,
        )
        attempted += count
        if not count:
            break
    print(f"Commercial projection refresh attempts: {attempted}.")


if __name__ == "__main__":
    main()
