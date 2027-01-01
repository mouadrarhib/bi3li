from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from app.customer_intelligence.automatic_review import safe_for_automatic_review
from app.customer_intelligence.contract import Proposals, parse_output, validate_catalog_resolutions
from app.customer_intelligence.evidence import InboxSource, Review, reuse_local_receipt, review
from app.customer_intelligence.provider import (
    ContextualExtractor,
    ExtractionError,
    ExtractionInput,
    ExtractionProvider,
)
from app.customer_intelligence.schemas import Identifier, Message
from app.customer_intelligence.state import CustomerState, ManualCity, admit, project
from app.resource_library.schemas import CatalogVehicle

REVISION_NOT_APPLIED = "revision_not_applied"


class ConversationAnalysis:
    """Project verified inbox sources chronologically; offline callers supply conversation order."""

    def __init__(
        self, conversation_id: str | None = None, *, inbox: Mapping[str, InboxSource] | None = None
    ) -> None:
        self._conversation_id = (
            uuid4().hex
            if conversation_id is None
            else TypeAdapter(Identifier).validate_python(conversation_id)
        )
        self._records: list[Review | ManualCity] = []
        self._positions: dict[tuple[str, str], int] = {}
        self._receipts: dict[tuple[str, str], Review] = {}
        self._inbox = inbox or {}
        self.failed_delivery_ids: frozenset[UUID] = frozenset()

    @property
    def state(self) -> CustomerState:
        # V2 has list-valued fields; callers must not be able to mutate the evidence ledger.
        return deepcopy(project(self._records))

    def state_through(self, timestamp: datetime, message_id: UUID) -> CustomerState:
        """Read the verified inbox projection through a particular message."""
        boundary = (timestamp, message_id.int)
        return deepcopy(
            project([record for record in self._records if self._time(record)[:2] <= boundary])
        )

    def set_manual_city(self, city: str | None) -> None:
        self._records.append(ManualCity(city))

    def prepare_extraction(self, message: Message) -> Review | ExtractionInput:
        """Reuse the exact source boundary used by validation, including for replacements."""
        previous = self._previous(message)
        if previous:
            return previous
        prefix = self._records[: self._index(message)]
        history = tuple(r.message for r in prefix if isinstance(r, Review))
        return ExtractionInput(message, history, deepcopy(project(prefix)))

    def analyze(self, message: Message, provider: ExtractionProvider) -> Review:
        source = self.prepare_extraction(message)
        if isinstance(source, Review):
            return source
        try:
            if isinstance(provider, ContextualExtractor):
                completion = provider.complete(source)
                raw = completion.adapted.proposals if completion.adapted else completion.raw_json
            else:
                raw = provider.extract(message, source.history)
        except ExtractionError:
            return self._accept(message, Proposals(issues=("provider_unavailable",)))
        return self.submit(message, raw, catalog={entry.id: entry for entry in source.vehicle_catalog})

    def submit(
        self,
        message: Message,
        raw: str | Proposals,
        *,
        catalog: Mapping[UUID, CatalogVehicle] | None = None,
        preserve_failed_revision: bool = False,
    ) -> Review:
        """Apply an untrusted completion through exactly the same boundary as live extraction."""
        if previous := self._previous(message):
            return previous
        proposals = parse_output(raw, message) if isinstance(raw, str) else raw
        return self._accept(
            message, validate_catalog_resolutions(proposals, catalog or {}),
            preserve_failed_revision=preserve_failed_revision,
        )

    def _time(self, record: Message | Review | ManualCity) -> tuple[datetime, int, str]:
        if isinstance(record, ManualCity):
            if record.created_at is None:
                raise ValueError("Missing manual edit timestamp.")
            return record.created_at, -1, ""
        message = record.message if isinstance(record, Review) else record
        source = self._inbox[message.source_message_id]
        return source.timestamp, source.message_id.int, message.source_part

    def _index(self, message: Message) -> int:
        if message.key in self._positions:
            return self._positions[message.key]
        if not self._inbox:
            return len(self._records)
        moment = self._time(message)
        return next(
            (i for i, record in enumerate(self._records) if self._time(record) > moment),
            len(self._records),
        )

    def restore(
        self,
        history: Sequence[Review | ManualCity],
        failed_delivery_ids: frozenset[UUID],
        *,
        reuse_verified_bindings: bool = False,
    ) -> None:
        """Keep original receipts for retries, but only replay the latest eligible sources."""
        self.failed_delivery_ids = failed_delivery_ids
        timeline: list[Review | ManualCity] = []
        effective: dict[tuple[str, str], Review] = {}
        for record in history:
            if isinstance(record, ManualCity):
                timeline.append(record)
                continue
            if self._previous(record.message) is not None:
                raise ValueError("Duplicate stored delivery.")
            self._receipts[record.message.key] = record
            if REVISION_NOT_APPLIED not in record.issues:
                effective[record.message.key] = record
        timeline.extend(
            r
            for r in effective.values()
            if self._inbox[r.message.source_message_id].message_id not in failed_delivery_ids
        )
        self._replay(
            [], sorted(timeline, key=self._time), reuse_verified_bindings=reuse_verified_bindings,
        )

    def _previous(self, message: Message) -> Review | None:
        if message.key not in self._receipts:
            other_part = "text" if message.source_part == "voice_transcript" else "voice_transcript"
            record = self._receipts.get((message.source_message_id, other_part))
            if record is not None and (record.message.speaker, record.message.reply_to) != (
                message.speaker,
                message.reply_to,
            ):
                raise ValueError("Conflicting message metadata.")
            return None
        prior = self._receipts[message.key]
        if prior.message == message:
            return None if prior.issues == ("provider_unavailable",) else deepcopy(prior)
        if (
            message.source_part != "voice_transcript"
            or message.revision <= prior.message.revision
            or message.speaker != prior.message.speaker
            or message.reply_to != prior.message.reply_to
        ):
            raise ValueError("Stale or conflicting source.")
        return None

    def _validate(
        self,
        prefix: list[Review | ManualCity],
        message: Message,
        output: Proposals,
        *,
        current: CustomerState | None = None,
        classify_automatic_review: bool = False,
    ) -> Review:
        before = project(prefix)
        history = [record.message for record in prefix if isinstance(record, Review)]
        catalog = before.catalog(self._conversation_id, message, history)
        bound = review(message, output, catalog, self._inbox.get(message.source_message_id))
        referenced = output.referenced.union(change.alias for change in bound.normalizations)
        result = admit(prefix, before, bound, referenced, current=current)
        result = replace(result, normalizations=bound.normalizations)
        if classify_automatic_review:
            result = replace(
                result,
                automatic_review_safe=safe_for_automatic_review(
                    output, result, catalog, before.history
                ),
            )
        return result

    def _accept(
        self, message: Message, output: Proposals, *, preserve_failed_revision: bool = False,
    ) -> Review:
        index = self._index(message)
        replacing = message.key in self._positions
        records = self._records[:index]
        # A delayed edit must have an existing target at source time and must
        # not displace a newer committed edit of that same target.
        delayed = not replacing and index < len(self._records)
        current = project(self._records) if delayed else None
        result = self._validate(
            records,
            message,
            output,
            current=current,
            classify_automatic_review=True,
        )
        if preserve_failed_revision and replacing and result.issues and self._records[index].operations:
            # A failed transcript revision must not silently retract accepted facts.
            result = replace(
                result, operations=(), issues=(*result.issues, REVISION_NOT_APPLIED),
                automatic_review_safe=False,
            )
            self._receipts[message.key] = result
            return deepcopy(result)
        self._receipts[message.key] = result
        records.append(result)
        suffix_start = index + 1 if replacing else index
        self._replay(records, self._records[suffix_start:])
        return deepcopy(result)

    def _replay(
        self,
        records: list[Review | ManualCity],
        suffix: Sequence[Review | ManualCity],
        *,
        reuse_verified_bindings: bool = False,
    ) -> None:
        # Revalidate only previously accepted evidence against its chronological prefix.
        # A delayed message, transcript change or delivery failure can invalidate later links.
        for later in suffix:
            if isinstance(later, ManualCity):
                records.append(later)
                continue
            if reuse_verified_bindings and not later.operations:
                # Still retain the message and its revision as context for later reviews.
                # An empty committed receipt has no transitions or orphan declarations to check.
                records.append(later)
                continue
            linked = {
                key
                for item in later.operations
                for key in (*item.scope, *item.compared)
                if key != item.key
            }
            referenced = frozenset(alias for alias, key in later.keys.items() if key in linked)
            if reuse_verified_bindings and (verified := reuse_local_receipt(later)) is not None:
                records.append(admit(records, project(records), verified, referenced))
                continue
            prior = Proposals(
                tuple(item.operation for item in later.operations),
                later.issues,
                referenced,
            )
            records.append(self._validate(records, later.message, prior))
        self._positions = {
            record.message.key: i for i, record in enumerate(records) if isinstance(record, Review)
        }
        self._records = records
