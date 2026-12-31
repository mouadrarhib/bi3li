"""Sales-confirmed city for Client Fiche; never alters the extraction ledger."""

from dataclasses import dataclass, field

from app.customer_intelligence.evidence import Bound, Review
from app.customer_intelligence.manual import ManualEdit
from app.customer_intelligence.persistence import FicheSnapshot
from app.customer_intelligence.state import ManualCity


@dataclass
class CityReview:
    established: Bound | None = None
    proposals: dict[str, Bound] = field(default_factory=dict)


def review_city(snapshot: FicheSnapshot) -> CityReview:
    """Replay decisions in ledger commit order, retaining still-valid source proposals."""
    result = CityReview()
    active = snapshot.state.history
    initialized = False
    locked = False
    manual_value = None
    for record in snapshot.records:
        if isinstance(record, ManualCity):
            locked, manual_value = True, record.value
        elif isinstance(record, ManualEdit) and record.change.field == "city":
            change = record.change
            if change.proposal_id:
                result.proposals.pop(change.proposal_id, None)
            if change.action == "reject_city":
                continue
            if change.action == "accept_city":
                # Explicit confirmation also establishes the fallback after unlock.
                result.established = active.get(change.proposal_id)
                initialized = True
            locked, manual_value = change.action != "unlock", change.result.value
        elif isinstance(record, Review):
            for observation in record.operations:
                if observation.field != "city":
                    continue
                if not initialized:
                    initialized = True
                    if not locked:
                        # Withdrawal of the first source must not promote a later proposal.
                        result.established = active.get(observation.key)
                        continue
                value = (
                    manual_value
                    if locked
                    else result.established.value
                    if result.established
                    else None
                )
                if observation.key in active and observation.value != value:
                    result.proposals[observation.key] = observation
    value = manual_value if locked else result.established.value if result.established else None
    result.proposals = {key: item for key, item in result.proposals.items() if item.value != value}
    return result
