from collections.abc import Sequence
from typing import Literal

ProcessingOutcome = Literal["succeeded", "partial_success", "failed"]


def processing_outcome(issues: Sequence[str], operation_count: int) -> ProcessingOutcome:
    if not issues:
        return "succeeded"
    return "partial_success" if operation_count else "failed"
