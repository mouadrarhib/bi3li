"""Project concrete, admitted customer requests into inbox assistance reasons."""

from uuid import UUID

from app.assistance.schemas import AssistanceReason, AssistanceSignal
from app.customer_intelligence.schemas import ActionEvent
from app.customer_intelligence.state import CustomerState

EVENT_REASONS = {
    "call_requested": AssistanceReason.CALLBACK_REQUESTED,
    "quotation_request": AssistanceReason.QUOTATION_REQUESTED,
    "pricing_request": AssistanceReason.PRICING_OR_NEGOTIATION,
    "negotiation": AssistanceReason.PRICING_OR_NEGOTIATION,
    "financing_inquiry": AssistanceReason.FINANCING_REQUESTED,
    "financing_discussion_request": AssistanceReason.FINANCING_REQUESTED,
}
ACTION_REASONS = {
    "call": AssistanceReason.CALLBACK_REQUESTED,
    "quotation": AssistanceReason.QUOTATION_REQUESTED,
    "financing_discussion": AssistanceReason.FINANCING_REQUESTED,
}


def request_signals(state: CustomerState, source_ids: set[UUID]) -> set[AssistanceSignal]:
    signals = set()
    active_events = (
        *state.events.values(),
        *(quote.request for quote in state.quotations.values() if quote.status == "open"),
    )
    for item in active_events:
        if (
            item.inbox is None
            or item.inbox.message_id not in source_ids
            or item.operation.subject != "customer"
            or not state.is_current(item)
        ):
            continue
        reason = EVENT_REASONS.get(item.kind) if item.kind else None
        if item.kind == "action_requested" and isinstance(item.operation.event, ActionEvent):
            reason = ACTION_REASONS.get(item.operation.event.action)
        if reason == AssistanceReason.CALLBACK_REQUESTED and state.permission("call") is False:
            continue
        if reason is not None:
            signals.add((item.inbox.message_id, reason))
    return signals
