"""Independent V2 inputs; only the inbox fixture is shared with the acceptance suite."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.conversations.models import Message as InboxMessage
from app.customer_intelligence.schemas import Message
from app.transcription.models import MessageTranscription


def source(handle: str, text: str, **changes) -> Message:
    return Message.model_validate(
        {
            "source_message_id": handle,
            "source_part": "text",
            "revision": 1,
            "speaker": "customer",
            "text": text,
            **changes,
        }
    )


def completion(message: Message, *operations: dict) -> str:
    return json.dumps(
        {
            "schema_version": "2",
            "operations": [
                {
                    "source_message_id": message.source_message_id,
                    "source_part": message.source_part,
                    "revision": message.revision,
                    "evidence": message.text,
                    "subject": message.speaker,
                    "basis": "confirmed",
                    "modality": "asserted",
                    "confidence_score": 0.98,
                    **operation,
                }
                for operation in operations
            ],
        }
    )


PLAN = {"operation": "create_opportunity", "operation_id": "p", "evidence_start": 0}


def event(kind: str, **fields) -> dict:
    return {"operation": "record_event", "operation_id": "e", "event": {"kind": kind, **fields}}


def budget(field: str, value: int, keys: dict[str, str] | None = None) -> dict:
    return {
        "operation": "correct_fact" if keys else "set_fact",
        "operation_id": field,
        **({"target_operation_id": keys[field]} if keys else {}),
        "fact": {
            "field": field,
            "value": value,
            "currency": "MAD",
            "currency_source_message_id": "change" if keys else "initial",
            "opportunity_id": keys["p"] if keys else {"local": "p"},
        },
    }


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("low,high", [(180000, 200000), (60000, 90000), (200000, 180000)])
def test_budget_pair_uses_final_range_in_either_order(analysis, low, high, reverse):
    original = source("initial", "Budget de 100000 à 150000 MAD.")
    first = analysis.submit(
        original,
        completion(original, PLAN, budget("budget_min", 100000), budget("budget_max", 150000)),
    )
    change = source("change", f"Correction : de {low} à {high} MAD.")
    pair = [budget("budget_min", low, first.keys), budget("budget_max", high, first.keys)]
    if reverse:
        pair.reverse()
    result = analysis.submit(change, completion(change, *pair))

    assert analysis.reopen().history() == [first, result]
    fields = analysis.reopen().state.opportunities[first.keys["p"]]
    if low > high:
        assert result.issues and not result.operations
        assert (fields["budget_min"].value, fields["budget_max"].value) == (100000, 150000)
    else:
        assert not result.issues and len(result.operations) == 2
        assert (fields["budget_min"].value, fields["budget_max"].value) == (low, high)
        assert {name: item.key for name, item in fields.items()} == result.keys


def test_stale_budget_endpoint_rejects_the_pair_but_not_unrelated_evidence(analysis):
    original = source("initial", "Budget de 100000 à 150000 MAD.")
    first = analysis.submit(
        original,
        completion(original, PLAN, budget("budget_min", 100000), budget("budget_max", 150000)),
    )
    update = source("update", "Minimum corrigé : 110000 MAD.")
    low = budget("budget_min", 110000, first.keys)
    low["fact"]["currency_source_message_id"] = "update"
    second = analysis.submit(update, completion(update, low))
    change = source("change", "De 180000 à 200000 MAD. Ne me rappelez plus.")
    result = analysis.submit(
        change,
        completion(
            change,
            budget("budget_max", 200000, first.keys),
            budget("budget_min", 180000, first.keys),
            event("call_refused"),
        ),
    )
    assert result.issues and list(result.keys) == ["e"]
    assert analysis.reopen().history() == [first, second, result]
    state = analysis.reopen().state
    fields = state.opportunities[first.keys["p"]]
    assert (fields["budget_min"].value, fields["budget_max"].value) == (110000, 150000)
    assert state.calls_allowed is False


def stage_at(analysis, message: Message, seconds: int) -> UUID:
    mid = analysis.stage(message)
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).message_timestamp = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
            seconds=seconds
        )
    return mid


@pytest.mark.parametrize(
    "older,newer,allowed",
    [
        (event("call_requested"), event("call_refused"), False),
        (event("call_refused"), event("call_requested"), True),
        (event("call_requested"), event("contact_directive", action="all", allowed=False), False),
        (event("contact_directive", action="all", allowed=True), event("call_refused"), False),
    ],
)
def test_delayed_consent_uses_inbox_chronology_not_commit_order(analysis, older, newer, allowed):
    late, recent = source("z", "A"), source("a", "B")
    recent_id = stage_at(analysis, recent, 2)
    late_id = stage_at(analysis, late, 1)
    first = analysis.reopen().submit(recent, completion(recent, newer), message_id=recent_id)
    second = analysis.reopen().submit(late, completion(late, older), message_id=late_id)

    assert not first.issues and not second.issues
    assert analysis.reopen().history() == [first, second]
    state = analysis.reopen().state
    assert state.calls_allowed is allowed and ("call" in state.drafts) is allowed
    assert first.keys["e"] in state.events and second.keys["e"] in state.history


@pytest.mark.parametrize("reverse", [False, True])
def test_refusal_wins_when_inbox_timestamps_are_equal(analysis, reverse):
    decisions = [("x", "call_requested"), ("y", "call_refused")]
    for handle, kind in reversed(decisions) if reverse else decisions:
        message = source(handle, "…")
        mid = stage_at(analysis, message, 1)
        analysis.reopen().submit(message, completion(message, event(kind)), message_id=mid)
    state = analysis.reopen().state
    assert state.calls_allowed is False and "call" not in state.drafts


def test_older_message_cannot_retract_a_later_refusal(analysis):
    earlier = source("earlier", "A")
    refusal = source("later", "B")
    mid = stage_at(analysis, earlier, 1)
    refusal_id = stage_at(analysis, refusal, 2)
    first = analysis.reopen().submit(
        refusal, completion(refusal, event("call_refused")), message_id=refusal_id
    )
    undo = {"operation": "retract", "operation_id": "undo", "target_operation_id": first.keys["e"]}
    result = analysis.reopen().submit(earlier, completion(earlier, undo), message_id=mid)
    assert result.issues and not result.operations
    assert analysis.reopen().state.calls_allowed is False


def test_revision_number_alone_cannot_retire_a_completed_transcript(analysis):
    call = source("call", "Rappelez-moi.")
    first = analysis.submit(call, completion(call, event("call_requested")))
    refusal = source("voice", "Ne me téléphonez plus.", source_part="voice_transcript")
    mid = analysis.stage(refusal)
    forged = refusal.model_copy(update={"revision": 2})
    with pytest.raises(ValueError):
        analysis.reopen().submit(forged, completion(forged), message_id=mid)
    second = analysis.reopen().submit(
        refusal, completion(refusal, event("call_refused")), message_id=mid
    )
    assert analysis.reopen().state.calls_allowed is False
    # Bypass stage(): the caller must not be able to manufacture a transcript update.
    with pytest.raises(ValueError):
        analysis.reopen().submit(forged, completion(forged), message_id=mid)
    assert analysis.reopen().history() == [first, second]
    state = analysis.reopen().state
    assert state.calls_allowed is False and not state.drafts
    assert analysis.reopen().submit(refusal, completion(refusal), message_id=mid) == second

    revised = forged.model_copy(update={"text": "Merci."})
    with analysis.sessions.begin() as db:
        transcript = db.scalars(
            select(MessageTranscription).where(MessageTranscription.message_id == mid)
        ).one()
        transcript.transcription_text = revised.text
    skipped = revised.model_copy(update={"revision": 3})
    with pytest.raises(ValueError):
        analysis.reopen().submit(skipped, completion(skipped), message_id=mid)
    assert analysis.reopen().state.calls_allowed is False
    third = analysis.reopen().submit(revised, completion(revised), message_id=mid)
    assert not third.issues and not third.operations
    assert analysis.reopen().history() == [first, second, third]
    assert analysis.reopen().state.directives["call"] == first.operations[0]


def quotation(analysis):
    request = source("q", "Un devis, s'il vous plaît.")
    quote = event(
        "quotation_request", opportunity_id={"local": "p"}, quotation_id={"create": "quotation"}
    )
    first = analysis.submit(request, completion(request, PLAN, quote))
    response = source("d", "Voici votre devis.", speaker="salesperson")
    delivery = event(
        "quotation_delivered", opportunity_id=first.keys["p"], quotation_id=first.keys["e"]
    )
    return first, response, completion(response, delivery)


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_unsent_quotation_cannot_close_a_request_or_consume_a_retry(analysis, status):
    first, response, raw = quotation(analysis)
    mid = analysis.stage(response)
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).status = status
    with pytest.raises(ValueError):
        analysis.reopen().submit(response, raw, message_id=mid)

    assert analysis.reopen().history() == [first]
    state = analysis.reopen().state
    assert state.quotations[first.keys["e"]].status == "open" and state.drafts == {"quotation"}
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).status = "delivered"
    success = analysis.reopen().submit(response, raw, message_id=mid)
    assert not success.issues and analysis.reopen().history() == [first, success]
    assert analysis.reopen().state.quotations[first.keys["e"]].status == "fulfilled"


def test_late_send_failure_reopens_quote_without_erasing_evidence(analysis):
    first, response, raw = quotation(analysis)
    mid = analysis.stage(response)
    sent = analysis.reopen().submit(response, raw, message_id=mid)
    assert not analysis.reopen().state.drafts
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).status = "failed"
    assert analysis.reopen().history() == [first, sent]
    state = analysis.reopen().state
    quote = state.quotations[first.keys["e"]]
    assert quote.status == "open" and quote.resolution is None and state.drafts == {"quotation"}

    retry = source("retry", response.text, speaker="salesperson")
    replacement = json.loads(raw)
    replacement["operations"][0]["source_message_id"] = "retry"
    delivered = analysis.submit(retry, json.dumps(replacement))
    assert not delivered.issues
    assert analysis.reopen().state.quotations[first.keys["e"]].resolution == delivered.operations[0]

    # Webhooks can advance a previously failed message to delivered. The retry was
    # valid when it committed and must remain readable along with its evidence.
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).status = "delivered"
    assert analysis.reopen().history() == [first, sent, delivered]
    assert analysis.reopen().state.quotations[first.keys["e"]].status == "fulfilled"


def test_late_failure_does_not_invalidate_a_committed_delivery_retraction(analysis):
    first, response, raw = quotation(analysis)
    mid = analysis.stage(response)
    sent = analysis.reopen().submit(response, raw, message_id=mid)
    correction = source("undo", "Correction.", speaker="salesperson")
    undo = {"operation": "retract", "operation_id": "undo", "target_operation_id": sent.keys["e"]}
    retracted = analysis.submit(correction, completion(correction, undo))
    assert not retracted.issues
    with analysis.sessions.begin() as db:
        db.get(InboxMessage, mid).status = "failed"
    assert analysis.reopen().history() == [first, sent, retracted]
    assert analysis.reopen().state.drafts == {"quotation"}
