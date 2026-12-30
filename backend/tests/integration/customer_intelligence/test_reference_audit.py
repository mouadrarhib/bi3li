from sqlalchemy import select

from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.schemas import Message
from tests.unit.customer_intelligence.test_local_references import CAPTURE


def test_repaired_receipt_and_original_survive_reload_and_duplicate(analysis):
    turn = CAPTURE["information"][-1]
    source = Message.model_validate(turn["message"])
    mid = analysis.stage(source)
    first = analysis.reopen().submit(source, turn["raw"], message_id=mid)
    duplicate, created = analysis.reopen().submit_once(source, "{}", message_id=mid)
    assert not created and duplicate.keys == first.keys
    assert duplicate.normalizations == first.normalizations
    with analysis.sessions.begin() as db:
        stored = db.scalars(select(IntelligenceEntry).filter_by(message_id=mid)).one()
        assert stored.reference_audit == {
            "raw_json": turn["raw"],
            "changes": [{"operation_id": "e1", "path": "event.opportunity_id", "alias": "p1"}],
        }
        assert stored.operation_count == 2 and stored.automatic_review_safe
    state = analysis.reopen().state
    (inquiry,) = state.active_signals
    assert inquiry.opportunity_id == first.keys["p1"]
    assert inquiry.operation.event.opportunity_id.local == "p1"
