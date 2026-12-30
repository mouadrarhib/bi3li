"""Offline human-labelled spans and transition checks; never part of admission."""

from app.customer_intelligence.evidence import Review
from app.customer_intelligence.state import CustomerState

SCORING_VERSION = 2


def consent_equivalent(
    before: CustomerState,
    receipt: Review,
    after: CustomerState,
    span: list[int],
    correction_span: list[int] | None = None,
) -> bool:
    """A corrected request or its explicit undo plus a refusal of that same channel."""
    if receipt.issues:
        return False
    old = before.directives.get("call")
    new = after.directives.get("call")
    if not old or old.kind != "call_requested" or not new or new not in receipt.operations:
        return False
    if new.kind != "call_refused" and not (
        new.kind == "contact_directive"
        and new.operation.event.action == "call"
        and new.operation.event.allowed is False
    ):
        return False
    if (
        before.calls_allowed is not True
        or after.calls_allowed is not False
        or old.key in after.events
    ):
        return False
    if {k: v.key for k, v in before.directives.items() if k != "call"} != {
        k: v.key for k, v in after.directives.items() if k != "call"
    }:
        return False
    evidence = receipt.message.text[slice(*span)]
    if not evidence or evidence not in new.operation.evidence:
        return False
    if len(receipt.operations) == 1:
        return (
            new.operation.operation == "correct_event"
            and new.operation.target_operation_id == old.key
        )
    # Only the independent consent audit supplies a separately labelled undo cue.
    cue = receipt.message.text[slice(*correction_span)] if correction_span else ""
    return (
        len(receipt.operations) == 2
        and new.operation.operation == "record_event"
        and any(
            b.operation.operation == "retract"
            and b.operation.target_operation_id == old.key
            and (evidence in b.operation.evidence or (cue and cue in b.operation.evidence))
            for b in receipt.operations
        )
    )


def reviewed_checks(
    strict: dict, labels: dict, before: CustomerState, receipt: Review, after: CustomerState
) -> dict:
    checks = strict.copy()
    if "usage_spans" in labels:
        usages = [b for b in receipt.operations if b.field == "intended_usage"]
        text = receipt.message.text
        approved = {text[slice(*span)] for span in labels["usage_spans"]}
        core = text[slice(*labels["usage_core"])]
        checks["intended_usage"] = len(usages) == 1 and all(
            core
            and core in b.operation.evidence
            and b.vehicle_id is None
            and set(after.vehicle_owners.values()) == {b.opportunity_id}
            and after.opportunities[b.opportunity_id].get(b.field) == b
            and (
                strict["intended_usage"]
                or (b.value in approved and b.value in b.operation.evidence)
            )
            for b in usages
        )
    if "refusal_span" in labels:
        valid = consent_equivalent(before, receipt, after, labels["refusal_span"])
        checks["events"] = checks["correction"] = valid
    if receipt.issues and labels:
        checks["clean_transition"] = False
    return checks
