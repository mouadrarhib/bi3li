"""Transactional V2 processing. The ledger is authoritative; projections are disposable."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.assistance.service import record_locked
from app.conversations.models import Conversation
from app.conversations.models import Message as InboxMessage
from app.customer_intelligence import queries
from app.customer_intelligence.assistance import request_signals
from app.customer_intelligence.contract import parse_output, proposed_catalog_id
from app.customer_intelligence.evidence import InboxSource, Review, bind_receipt, receipt_catalog
from app.customer_intelligence.fiche_schemas import ManualChange
from app.customer_intelligence.local_references import Normalization
from app.customer_intelligence.manual import ManualEdit, ManualSalesEdit
from app.customer_intelligence.models import IntelligenceEntry, IntelligenceOperation
from app.customer_intelligence.provider import ExtractionInput
from app.customer_intelligence.sales_schemas import ManualSalesChange
from app.customer_intelligence.schemas import CustomerIntelligenceV2, Message
from app.customer_intelligence.service import ConversationAnalysis
from app.customer_intelligence.state import CustomerState, ManualCity
from app.customer_intelligence.v3 import Compilation
from app.resource_library.queries import catalog_vehicles
from app.resource_library.schemas import CatalogVehicle

_SENT = {"sent", "delivered", "read"}


class AnalysisBusy(ValueError):
    """Another process is analyzing this conversation."""


@dataclass(frozen=True)
class FicheSnapshot:
    state: CustomerState
    records: list[Review | ManualCity | ManualEdit | ManualSalesEdit]
    revision: int


def _restore(
    conversation_id: UUID,
    entries: Sequence[IntelligenceEntry | queries.FicheLedgerRow],
    *,
    incoming: tuple[str, InboxSource] | None = None,
    include_audit: bool = True,
    include_legacy_city: bool = True,
    reuse_verified_bindings: bool = False,
) -> tuple[ConversationAnalysis, list[Review | ManualCity]]:
    """Verify receipts in commit order, then project eligible evidence in inbox order."""
    sources = {
        entry.source_message_id: InboxSource(entry.inbox.message_timestamp, entry.inbox.id)
        for entry in entries
        if entry.source_message_id is not None and entry.inbox is not None
    }
    if incoming is not None:
        handle, source = incoming
        sources[handle] = source
    analysis = ConversationAnalysis(str(conversation_id), inbox=sources)
    history: list[Review | ManualCity] = []
    timeline: list[Review | ManualCity] = []
    receipts: list[Review] = []
    failed: set[UUID] = set()
    # A new city edit takes over the old city writer. The old receipts remain auditable.
    city_edit_position = max(
        (entry.position for entry in entries if entry.manual_edit
         and entry.manual_edit.get("field") == "city"
         and entry.manual_edit.get("action") != "reject_city"),
        default=0,
    )
    for position, entry in enumerate(entries, 1):
        if entry.position != position or [op.ordinal for op in entry.operations] != list(
            range(entry.operation_count)
        ):
            raise ValueError("Incomplete intelligence ledger.")
        if entry.manual_edit is not None:
            continue
        if entry.manual_request_id is not None:
            city = ManualCity(entry.manual_city, entry.created_at, entry.manual_request_id)
            history.append(city)
            if include_legacy_city and entry.position > city_edit_position:
                timeline.append(city)
            continue
        if entry.inbox is None:
            raise ValueError("Missing inbox source for stored receipt.")
        if (entry.inbox.direction == "outbound") != (entry.speaker == "salesperson"):
            raise ValueError("Stored evidence conflicts with the inbox direction.")
        message = Message(
            source_message_id=entry.source_message_id,
            source_part=entry.source_part,
            revision=entry.revision,
            speaker=entry.speaker,
            text=entry.source_text,
            reply_to=entry.reply_to,
        )
        if reuse_verified_bindings and not entry.operation_count:
            review = Review(message, (), tuple(entry.issues))
        else:
            accepted = CustomerIntelligenceV2.model_validate_json(
                json.dumps(
                    {"schema_version": "2", "operations": [op.payload for op in entry.operations]}
                )
            )
            review = bind_receipt(
                message,
                accepted,
                tuple(entry.issues),
                sources[message.source_message_id],
                receipt_catalog(str(conversation_id), message, receipts),
            )
        if [op.key for op in review.operations] != [op.operation_key for op in entry.operations]:
            raise ValueError("Stored intelligence operations failed verification.")
        if include_audit and entry.reference_audit:
            review = replace(review, normalizations=tuple(
                Normalization(**change) for change in entry.reference_audit["changes"]
            ))
        if entry.inbox.direction == "outbound" and entry.inbox.status not in _SENT:
            failed.add(entry.inbox.id)
        receipts.append(review)
        history.append(review)
        timeline.append(review)
    analysis.restore(timeline, frozenset(failed), reuse_verified_bindings=reuse_verified_bindings)
    return analysis, history


def restore_fiche_snapshot(
    conversation_id: UUID,
    entries: Sequence[IntelligenceEntry | queries.FicheLedgerRow],
    *,
    reuse_verified_bindings: bool = False,
) -> FicheSnapshot:
    """Build the same committed snapshot for a single or batched ledger read."""
    analysis, history = _restore(
        conversation_id, entries, include_audit=False, include_legacy_city=False,
        reuse_verified_bindings=reuse_verified_bindings,
    )
    originals = iter(history)
    records = []
    for entry in entries:
        if entry.manual_edit is None:
            records.append(next(originals))
        elif entry.manual_edit.get("kind") == "sales_entry":
            records.append(ManualSalesEdit(
                entry.manual_request_id, entry.user_id, entry.created_at,
                ManualSalesChange.model_validate(entry.manual_edit),
            ))
        else:
            records.append(ManualEdit(
                entry.manual_request_id, entry.user_id, entry.created_at,
                ManualChange.model_validate(entry.manual_edit),
            ))
    return FicheSnapshot(analysis.state, records, len(entries))


class PersistentConversationAnalysis:
    """One user-owned conversation; each public operation uses a fresh transaction."""

    def __init__(
        self, sessions: sessionmaker[Session], *, user_id: UUID, conversation_id: UUID
    ) -> None:
        self._sessions = sessions
        self._user_id = user_id
        self._conversation_id = conversation_id

    @property
    def user_id(self) -> UUID:
        return self._user_id

    @contextmanager
    def extraction_lock(self) -> Iterator["PersistentConversationAnalysis"]:
        """Pin one PostgreSQL connection, without keeping a transaction open during AI."""
        key = int.from_bytes(self._conversation_id.bytes[8:], signed=True)
        with self._sessions() as db, db.get_bind().connect() as connection:
            try:
                with connection.begin():
                    locked = connection.scalar(
                        select(func.pg_try_advisory_lock(key)).where(
                            Conversation.user_id == self._user_id,
                            Conversation.id == self._conversation_id,
                        )
                    )
            except SQLAlchemyError:
                connection.invalidate()
                raise
            if locked is None:
                raise LookupError("Conversation not found.")
            if not locked:
                raise AnalysisBusy("Conversation extraction is in progress.")
            try:
                yield PersistentConversationAnalysis(
                    sessionmaker(bind=connection),
                    user_id=self._user_id,
                    conversation_id=self._conversation_id,
                )
            finally:
                try:
                    with connection.begin():
                        connection.execute(select(func.pg_advisory_unlock(key)))
                except SQLAlchemyError:
                    # Never return a connection that might still hold the session lock.
                    connection.invalidate()
                    raise

    def _entries(self, db: Session, *, write: bool = False) -> Sequence[IntelligenceEntry]:
        return queries.load_entries(
            db, user_id=self._user_id, conversation_id=self._conversation_id, for_update=write
        )

    @property
    def state(self) -> CustomerState:
        with self._sessions.begin() as db:
            analysis, _ = _restore(self._conversation_id, self._entries(db))
            return analysis.state

    def history(self) -> list[Review | ManualCity]:
        """Original evidence and manual changes, including superseded and retracted claims."""
        with self._sessions.begin() as db:
            _, history = _restore(self._conversation_id, self._entries(db))
            return history

    def read_snapshot(self, db: Session, *, for_update: bool = False) -> FicheSnapshot:
        """Read current state and original receipts together, without private provider audit data."""
        entries = queries.load_entries(
            db, user_id=self._user_id, conversation_id=self._conversation_id,
            include_audit=False, for_update=for_update,
        )
        return restore_fiche_snapshot(self._conversation_id, entries)

    def append_manual_edit(
        self, db: Session, *, position: int, request_id: UUID, change: ManualChange
    ) -> ManualEdit:
        stamp = self.append_manual_record(db, position=position, request_id=request_id, change=change)
        return ManualEdit(request_id, self._user_id, stamp, change)

    def append_manual_record(
        self, db: Session, *, position: int, request_id: UUID, change: ManualChange | ManualSalesChange,
    ) -> datetime:
        """Append after the caller has locked the conversation and checked its revision."""
        entry = IntelligenceEntry(
            user_id=self._user_id,
            conversation_id=self._conversation_id,
            position=position,
            created_at=func.clock_timestamp(),
            manual_request_id=request_id,
            manual_edit=change.model_dump(mode="json"),
            operation_count=0,
            issues=[],
        )
        db.add(entry)
        db.flush()
        queries.notify_fiche(db, self._user_id, self._conversation_id, position)
        return entry.created_at

    def state_through(self, db: Session, timestamp: datetime, message_id: UUID) -> CustomerState:
        analysis, _ = _restore(self._conversation_id, self._entries(db))
        return analysis.state_through(timestamp, message_id)

    def message_permission(self, db: Session) -> bool | None:
        return self.state_in_transaction(db).permission("message")

    def state_in_transaction(self, db: Session) -> CustomerState:
        analysis, _ = _restore(self._conversation_id, self._entries(db))
        return analysis.state

    def _transcript(
        self, db: Session, entries: Sequence[IntelligenceEntry], message_id: UUID
    ) -> tuple[str, int]:
        # Version the locked, completed text against the last committed snapshot.
        text = queries.lock_transcript(db, user_id=self._user_id, message_id=message_id)
        previous = next(
            (
                entry
                for entry in reversed(entries)
                if entry.message_id == message_id and entry.source_part == "voice_transcript"
            ),
            None,
        )
        revision = 1
        if previous is not None:
            revision = previous.revision
            if previous.source_text != text:
                revision += 1
        return text, revision

    def prepare_extraction(
        self, message_id: UUID, *, intent: str = "current",
    ) -> Review | ExtractionInput:
        """Read owned inbox evidence and release all locks before contacting the provider."""
        with self._sessions.begin() as db:
            entries = self._entries(db)
            inbox = queries.lock_message(
                db,
                user_id=self._user_id,
                conversation_id=self._conversation_id,
                message_id=message_id,
            )
            if inbox.is_historical != (intent == "authorized_history"):
                raise LookupError("Message not available for this extraction intent.")
            if inbox.direction == "outbound" and inbox.status not in _SENT:
                raise ValueError("Evidence requires a successful outbound send.")
            prior = {e.message_id: e for e in entries if e.message_id is not None}
            previous = prior.get(message_id)
            reply_to = None
            if inbox.reply_to_id:
                parent = prior.get(inbox.reply_to_id)
                reply_to = parent.source_message_id if parent else str(inbox.reply_to_id)
            voice = inbox.message_type == "audio"
            text, revision = (
                self._transcript(db, entries, message_id) if voice else (inbox.content, 1)
            )
            message = Message(
                source_message_id=previous.source_message_id if previous else str(message_id),
                source_part="voice_transcript" if voice else "text",
                revision=revision,
                speaker="customer" if inbox.direction == "inbound" else "salesperson",
                text=text,
                reply_to=previous.reply_to if previous else reply_to,
            )
            source = InboxSource(inbox.message_timestamp, inbox.id)
            analysis, _ = _restore(
                self._conversation_id, entries, incoming=(message.source_message_id, source)
            )
            prepared = analysis.prepare_extraction(message)
            if isinstance(prepared, Review):
                return prepared
            return replace(
                prepared, vehicle_catalog=tuple(catalog_vehicles(db, self._user_id).values())
            )

    def _check_source(
        self, db: Session, entries: Sequence[IntelligenceEntry], message_id: UUID, message: Message
    ) -> InboxMessage:
        inbox = queries.lock_message(
            db, user_id=self._user_id, conversation_id=self._conversation_id, message_id=message_id
        )
        aliases = {e.source_message_id: e.message_id for e in entries if e.message_id is not None}
        if aliases.get(message.source_message_id, message_id) != message_id or any(
            handle != message.source_message_id and key == message_id
            for handle, key in aliases.items()
        ):
            raise ValueError("Conflicting source handle.")
        speaker = "customer" if inbox.direction == "inbound" else "salesperson"
        reply = aliases.get(message.reply_to)
        if message.reply_to is not None and reply is None:
            # A reply can precede processing of its parent; only its actual UUID is known.
            reply = UUID(message.reply_to)
        if message.speaker != speaker or reply != inbox.reply_to_id:
            raise ValueError("Conflicting message metadata.")
        text = inbox.content
        if message.source_part == "voice_transcript":
            text, revision = self._transcript(db, entries, message_id)
            if message.revision != revision:
                raise ValueError("Stale or unverified transcript revision.")
        if message.text != text:
            raise ValueError("Stale or conflicting source.")
        return inbox

    def submit(self, message: Message, raw: str, *, message_id: UUID) -> Review:
        """Bind a caller's opaque source handle to the actual owned inbox message."""
        result, _ = self.submit_once(message, raw, message_id=message_id)
        return result

    def submit_once(
        self,
        message: Message,
        raw: str,
        *,
        message_id: UUID,
        offered_vehicles: tuple[CatalogVehicle, ...] | None = None,
        compilation: Compilation | None = None,
        authorized_history: bool = False,
    ) -> tuple[Review, bool]:
        """Report whether this completion won the existing transactional idempotency check."""
        with self._sessions.begin() as db:
            entries = self._entries(db, write=True)
            inbox = self._check_source(db, entries, message_id, message)
            duplicate = any(
                e.message_id == message_id
                and e.source_part == message.source_part
                and e.revision == message.revision
                for e in entries
            )
            if not duplicate and inbox.direction == "outbound" and inbox.status not in _SENT:
                # A pending send can still succeed. Do not consume its idempotency key.
                raise ValueError("Evidence requires a successful outbound send.")
            source = InboxSource(inbox.message_timestamp, inbox.id)
            analysis, _ = _restore(
                self._conversation_id, entries, incoming=(message.source_message_id, source)
            )
            proposals = compilation.proposals if compilation else parse_output(raw,message)
            catalog = {}
            if not duplicate and (ids := {
                vehicle_id
                for operation in proposals.operations
                if (vehicle_id := proposed_catalog_id(operation)) is not None
            }):
                catalog = catalog_vehicles(db, self._user_id)
                locked = catalog_vehicles(db, self._user_id, ids=tuple(ids))
                offered = (
                    {row.id: row for row in offered_vehicles}
                    if offered_vehicles is not None
                    else catalog
                )
                for vehicle_id in ids:
                    if locked.get(vehicle_id) != catalog.get(vehicle_id) or (
                        locked.get(vehicle_id) != offered.get(vehicle_id)
                    ):
                        catalog.pop(vehicle_id, None)
            result = analysis.submit(
                message, proposals, catalog=catalog, preserve_failed_revision=True,
            )
            # submit enforces conflicting/stale delivery rules before the idempotent return.
            if duplicate:
                return result, False
            db.add(
                IntelligenceEntry(
                    user_id=self._user_id,
                    conversation_id=self._conversation_id,
                    position=len(entries) + 1,
                    message_id=message_id,
                    source_message_id=message.source_message_id,
                    source_part=message.source_part,
                    revision=message.revision,
                    speaker=message.speaker,
                    source_text=message.text,
                    reply_to=message.reply_to,
                    issues=list(result.issues),
                    automatic_review_safe=result.automatic_review_safe,
                    reference_audit={
                        **({"raw_json":raw} if "\x00" not in raw else {"escaped_json":json.dumps(raw)}),
                        **({"version":3,"origins":compilation.origins} if compilation else {}),
                        **({"variant":"grouped","paths":compilation.paths}
                           if compilation and compilation.paths is not None else {}),
                        "changes": [asdict(change) for change in result.normalizations],
                        **({"intent": "authorized_history"} if authorized_history else {}),
                    } if result.normalizations or compilation or authorized_history else None,
                    failed_delivery_ids=sorted(analysis.failed_delivery_ids),
                    operation_count=len(result.operations),
                    operations=[
                        IntelligenceOperation(
                            ordinal=ordinal,
                            operation_key=item.key,
                            payload=item.operation.model_dump(mode="json", exclude_none=True),
                        )
                        for ordinal, item in enumerate(result.operations)
                    ],
                )
            )
            queries.notify_fiche(db, self._user_id, self._conversation_id, len(entries) + 1)
            if result.operations and inbox.direction == "inbound":
                signals = request_signals(analysis.state, {message_id})
                record_locked(
                    db, user_id=self._user_id, conversation_id=self._conversation_id, signals=signals
                )
            return result, True

    def set_manual_city(self, city: str | None, *, request_id: UUID) -> None:
        """A manual clear is a locked null, distinct from a missing field."""
        with self._sessions.begin() as db:
            entries = self._entries(db, write=True)
            for entry in entries:
                if entry.manual_request_id == request_id:
                    if entry.manual_edit is not None or entry.manual_city != city:
                        raise ValueError("Conflicting manual request.")
                    return
            analysis, _ = _restore(self._conversation_id, entries)
            analysis.set_manual_city(city)
            db.add(
                IntelligenceEntry(
                    user_id=self._user_id,
                    conversation_id=self._conversation_id,
                    position=len(entries) + 1,
                    manual_request_id=request_id,
                    manual_city=city,
                    operation_count=0,
                    issues=[],
                )
            )
            queries.notify_fiche(db, self._user_id, self._conversation_id, len(entries) + 1)
