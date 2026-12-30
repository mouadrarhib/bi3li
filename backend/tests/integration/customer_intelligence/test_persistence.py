"""Database guarantees beyond the shared V2 acceptance cases."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.customer_intelligence.models import IntelligenceEntry, IntelligenceOperation
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.state import CustomerState, ManualCity
from tests.unit.customer_intelligence.wire import (
    CAR,
    NEW_QUOTE,
    PLAN,
    car,
    encode,
    event,
    fact,
    plan,
)


def source(mid="1", text="…", **changes):
    return Message.model_validate(
        {
            "source_message_id": mid,
            "source_part": "text",
            "revision": 1,
            "speaker": "customer",
            "text": text,
            **changes,
        }
    )


def counts(inbox):
    with inbox.sessions() as db:
        return tuple(
            db.scalar(
                select(func.count())
                .select_from(model)
                .where(
                    model.user_id == inbox.user_id, model.conversation_id == inbox.conversation_id
                )
            )
            for model in (IntelligenceEntry, IntelligenceOperation)
        )


def test_simultaneous_first_deliveries_commit_once(analysis):
    message = source()
    mid = analysis.stage(message)
    barrier = Barrier(2)

    def submit(kind):
        store = analysis.reopen()
        barrier.wait(timeout=10)
        return store.submit(message, encode(message, event(kind)), message_id=mid)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(submit, ["call_requested", "call_refused"])
    assert first == second and not first.issues
    assert counts(analysis) == (1, 1)
    assert analysis.reopen().history() == [first]
    assert analysis.state.directives["call"] == first.operations[0]


def test_exception_after_inserts_rolls_back_whole_delivery_and_allows_retry(analysis):
    message = source(text="Clio")
    mid = analysis.stage(message)
    raw = encode(message, plan(), car(), fact("model", "Clio", CAR))

    def fail(mapper, connection, target):
        raise RuntimeError("interrupted transaction")

    sql_event.listen(IntelligenceOperation, "after_insert", fail)
    try:
        with pytest.raises(RuntimeError, match="interrupted"):
            analysis.reopen().submit(message, raw, message_id=mid)
    finally:
        sql_event.remove(IntelligenceOperation, "after_insert", fail)
    assert counts(analysis) == (0, 0)
    assert analysis.state == CustomerState()
    assert not analysis.reopen().submit(message, raw, message_id=mid).issues
    assert counts(analysis) == (1, 3)


def test_owner_and_source_must_match_at_service_and_database_boundaries(analysis, new_inbox):
    other = new_inbox()
    message = source()
    mid = analysis.stage(message)
    raw = encode(message, event("call_requested"))
    original = analysis.reopen().submit(message, raw, message_id=mid)
    unauthorized = PersistentConversationAnalysis(
        analysis.sessions, user_id=other.user_id, conversation_id=analysis.conversation_id
    )
    with pytest.raises(LookupError):
        _ = unauthorized.state
    with pytest.raises(LookupError):
        unauthorized.history()
    with pytest.raises(LookupError):
        unauthorized.submit(message, raw, message_id=mid)
    with pytest.raises(LookupError):
        unauthorized.set_manual_city("Fès", request_id=uuid4())
    with pytest.raises(LookupError):
        other.reopen().submit(message, raw, message_id=mid)
    with pytest.raises(IntegrityError) as error, other.sessions.begin() as db:
        db.add(
            IntelligenceEntry(
                user_id=other.user_id,
                conversation_id=other.conversation_id,
                position=1,
                message_id=mid,
                source_message_id="1",
                source_part="text",
                revision=1,
                speaker="customer",
                source_text="…",
                issues=[],
                operation_count=0,
            )
        )
    assert error.value.orig.diag.constraint_name == "fk_intelligence_entry_message"
    assert counts(other) == (0, 0)
    private = other.submit(message, encode(message, event("call_refused")))
    assert private.keys != original.keys
    assert analysis.state.calls_allowed is True and other.state.calls_allowed is False
    forged = source("2")
    result = other.submit(
        forged,
        encode(
            forged,
            {
                "operation": "retract",
                "target_operation_id": original.keys["op0"],
            },
        ),
    )
    assert result.issues and not result.operations
    assert analysis.reopen().history() == [original]


def test_caller_cannot_change_inbox_evidence_or_rebind_source_handles(analysis):
    message = source()
    mid = analysis.stage(message)
    store = analysis.reopen()
    for change in (
        {"speaker": "salesperson"},
        {"text": "changed"},
        {"source_part": "voice_transcript"},
        {"reply_to": str(uuid4())},
    ):
        forged = message.model_copy(update=change)
        with pytest.raises(ValueError):
            store.submit(forged, encode(forged, event("call_requested")), message_id=mid)
    assert counts(analysis) == (0, 0)
    store.submit(message, encode(message, event("call_requested")), message_id=mid)
    alternate = source("2")
    another_id = analysis.stage(alternate)
    for delivery, key in ((message, another_id), (alternate, mid)):
        with pytest.raises(ValueError, match="handle"):
            store.submit(delivery, encode(delivery, event("call_refused")), message_id=key)
    assert counts(analysis) == (1, 1) and analysis.state.calls_allowed is True


def test_empty_and_rejected_receipts_are_idempotent_without_intelligence_changes(analysis):
    for message, raw in [
        (source("1", "Appelez-moi."), '{"schema_version":"2","operations":[]}'),
        (source("2", "Ne me rappelez pas."), "invalid"),
    ]:
        initial = analysis.submit(message, raw)
        replay = analysis.submit(message, encode(message, event("call_requested")))
        assert replay == initial and not replay.operations
        assert analysis.state == CustomerState()
    assert counts(analysis) == (2, 0)


def test_replaced_transcript_retires_dependents_but_keeps_the_original_history(analysis):
    old = source(text="Fès", source_part="voice_transcript")
    first = analysis.submit(old, encode(old, plan(), fact("city", "Fès")))
    later = source("2", "Rabat")
    second = analysis.submit(
        later,
        encode(
            later,
            fact("city", "Rabat", operation="correct_fact", target_operation_id=first.keys["op1"]),
            event(
                "call_requested",
                context_sources=[
                    {
                        "source_message_id": "1",
                        "source_part": "voice_transcript",
                        "revision": 1,
                    }
                ],
            ),
            event("pricing_request", {"opportunity_id": first.keys["plan"]}),
            fact("preferred_language", "ar"),
        ),
    )
    assert analysis.state.city.value == "Rabat" and analysis.state.calls_allowed
    replacement = source(text="…", source_part="voice_transcript", revision=2)
    third = analysis.submit(replacement, encode(replacement))
    assert analysis.reopen().history() == [first, second, third]
    assert set(analysis.state.history) == {second.keys["op3"]}
    assert not analysis.state.opportunities and not analysis.state.city
    assert analysis.state.calls_allowed is None and counts(analysis) == (3, 6)


def test_recover_corrections_clears_resolutions_and_retractions(analysis):
    first = source(text="Fès")
    original = analysis.submit(
        first,
        encode(
            first,
            plan(),
            event("pricing_request", PLAN),
            fact("city", "Fès"),
            event(
                "agreed_appointment",
                {"appointment_action": "meeting", "appointment_at": "2027-03-01T10:00:00+01:00"},
            ),
        ),
    )
    next_message = source("2")
    changes = analysis.submit(
        next_message,
        encode(
            next_message,
            event(
                "financing_inquiry",
                {"opportunity_id": original.keys["plan"]},
                operation="correct_event",
                target_operation_id=original.keys["op1"],
            ),
            {"operation": "clear_fact", "target_operation_id": original.keys["op2"]},
            {
                "operation": "resolve_event",
                "target_operation_id": original.keys["op3"],
                "resolution": "cancelled",
            },
        ),
    )
    assert not changes.issues and analysis.state.city is None
    assert [e.kind for e in analysis.state.events.values()] == ["financing_inquiry"]
    last = source("3")
    undo = analysis.submit(
        last,
        encode(
            last,
            *[
                {"operation": "retract", "target_operation_id": key}
                for key in changes.keys.values()
            ],
        ),
    )
    assert not undo.issues and analysis.state.city.value == "Fès"
    assert [e.kind for e in analysis.state.events.values()] == [
        "pricing_request",
        "agreed_appointment",
    ]
    assert analysis.reopen().history() == [original, changes, undo]


def test_new_python_process_recovers_committed_state_and_deduplicates(analysis, postgres):
    message = source(text="Clio")
    mid = analysis.stage(message)
    review = analysis.reopen().submit(
        message,
        encode(
            message,
            plan(),
            car(),
            fact("model", "Clio", CAR),
            event("quotation_request", {**CAR, **NEW_QUOTE}),
        ),
        message_id=mid,
    )
    request_id = uuid4()
    analysis.reopen().set_manual_city(None, request_id=request_id)
    program = """
import json, sys
from uuid import UUID
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.schemas import Message

url, owner, conversation, mid, request, source = sys.argv[1:]
store = PersistentConversationAnalysis(sessionmaker(create_engine(url)),
    user_id=UUID(owner), conversation_id=UUID(conversation))
store.set_manual_city(None, request_id=UUID(request))
result = store.submit(Message.model_validate_json(source), 'invalid', message_id=UUID(mid))
state = store.state
print(json.dumps([result.keys, state.city.value, list(state.quotations), sorted(state.drafts)]))
"""
    output = subprocess.check_output(
        [
            sys.executable,
            "-B",
            "-c",
            program,
            str(postgres.url),
            str(analysis.user_id),
            str(analysis.conversation_id),
            str(mid),
            str(request_id),
            message.model_dump_json(),
        ],
        text=True,
    )
    assert json.loads(output) == [review.keys, None, [review.keys["op3"]], ["quotation"]]
    assert counts(analysis) == (2, 4)
    assert analysis.reopen().history() == [review, ManualCity(None)]
    with pytest.raises(ValueError, match="Conflicting manual"):
        analysis.reopen().set_manual_city("Fès", request_id=request_id)
