"""On-demand extraction through the same transactional boundary as offline V2 submissions."""

import json
from uuid import UUID

from pydantic import BaseModel, Field

from app.customer_intelligence.evidence import Review
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.provider import ContextualExtractor
from app.customer_intelligence.views import persisted_state


class ValidationDecisions(BaseModel):
    accepted: dict[str, str]
    issues: tuple[str, ...]
    rejected_indices: list[int] | None = None


class AnalysisResult(BaseModel):
    reused_receipt: bool
    validation: ValidationDecisions
    ai_input: dict[str, object] | None = Field(default=None, repr=False)
    raw_json: str | None = Field(default=None, repr=False)
    persisted_state: dict[str, object] | None = Field(default=None, repr=False)


def _rejected_indices(raw: str, receipt: Review) -> list[int] | None:
    """Correlate original positions with the receipt, never infer reasons from issue order."""
    if any(
        code in {"invalid_json", "invalid_output", "invalid_v2_envelope"} for code in receipt.issues
    ):
        return None
    accepted = receipt.keys
    return [
        index
        for index, item in enumerate(json.loads(raw)["operations"])
        if not isinstance(item, dict)
        or not isinstance(item.get("operation_id"), str)
        or item["operation_id"] not in accepted
    ]


def analyze_message(
    store: PersistentConversationAnalysis,
    message_id: UUID,
    provider: ContextualExtractor,
    *,
    evaluate: bool = False,
) -> AnalysisResult:
    source = store.prepare_extraction(message_id)
    completion = None
    if isinstance(source, Review):
        receipt = source
    else:
        proposal = provider.complete(source)
        receipt, created = store.submit_once(
            source.message, proposal.raw_json, message_id=message_id
        )
        # A concurrent writer's receipt cannot be attributed to this call's raw output.
        if created:
            completion = proposal

    decisions = ValidationDecisions(accepted=receipt.keys, issues=receipt.issues)
    result = AnalysisResult(reused_receipt=completion is None, validation=decisions)
    if evaluate:
        if completion is not None:
            result.ai_input = completion.ai_input
            result.raw_json = completion.raw_json
            result.validation.rejected_indices = _rejected_indices(completion.raw_json, receipt)
        # Read through a new session after commit, not the provider's preflight snapshot.
        result.persisted_state = persisted_state(store.state)
    return result
