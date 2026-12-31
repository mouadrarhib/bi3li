from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.assistance.schemas import AssistanceReason
from app.customer_intelligence.assistance import request_signals
from app.customer_intelligence.evidence import InboxSource
from app.customer_intelligence.schemas import Message
from app.customer_intelligence.service import ConversationAnalysis
from tests.unit.customer_intelligence.wire import PLAN, encode, event, plan


@pytest.mark.parametrize(
    ("kind", "content", "scope", "expected"),
    [
        (
            "financing_inquiry",
            "Comment obtenir un financement ?",
            PLAN,
            AssistanceReason.FINANCING_REQUESTED,
        ),
        ("financing_approved", "Ma banque a accepté le financement.", PLAN, None),
        ("budget", "Mon budget est de 90 000 MAD.", PLAN | {"content": "90 000 MAD"}, None),
        ("call_refused", "Ne m'appelez pas.", {}, None),
    ],
)
def test_only_actionable_admitted_requests_become_assistance_signals(
    kind, content, scope, expected
):
    message_id = uuid4()
    source = Message(
        source_message_id=str(message_id),
        source_part="text",
        revision=1,
        text=content,
        speaker="customer",
    )
    analysis = ConversationAnalysis(
        inbox={source.source_message_id: InboxSource(datetime.now(UTC), message_id)}
    )
    receipt = analysis.submit(source, encode(source, plan(), event(kind, scope)))

    assert not receipt.issues
    assert request_signals(analysis.state, {message_id}) == (
        {(message_id, expected)} if expected is not None else set()
    )
    assert request_signals(analysis.state, {uuid4()}) == set()
