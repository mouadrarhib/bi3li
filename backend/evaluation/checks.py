"""Read actual projected state using the original 4.17 assertion vocabulary."""

from app.customer_intelligence.evidence import Bound
from app.customer_intelligence.state import CustomerState

# Manually calculated from the scoring policy, one expectation per turn. In particular
# neither a refusal nor a bare acknowledgement is another sales engagement.
SCORES = {
    "partner-corsa": (32, 35, 35, 35, 35),
    "price-not-quote": (11, 26),
    "info-ack": (17, 17, 17),
    "question-ack": (11, 11, 11),
    "cash-centimes": (26,),
    "ambiguous-currency": (11, 11),
    "loan-question": (17,),
    "loan-blocker": (11, 21),
    "city-correction": (0, 0),
    "manual-value": (0, 0),
    "monthly-currency": (21,),
    "quote-delivered": (32, 32, 11),
    "second-vehicle": (32, 35, 32),
    "separate-trims": (15, 21),
    "voice-revision": (32, 11, 32),
    "transcript-language": (32,),
    "seller-not-evidence": (0, 0),
    "trade-in-negative": (11,),
    "arabic-consent": (0, 0, 0),
    "deferred-vs-ready": (11,),
}


def _value(value: object) -> str:
    if value is None:
        return "null"
    return str(value).lower() if isinstance(value, bool) else str(value)


def _source(item: Bound) -> str:
    return f"{item.source_message_id}:{item.operation.source_part}"


def observed(state: CustomerState) -> set[str]:
    result = {
        f"opportunities:{len(state.opportunities)}",
        f"vehicles:{len(state.vehicles)}",
        f"profile:city:{_value(state.city.value if state.city else None)}",
        f"consent:call:{_value(state.calls_allowed)}",
    }

    def field(owner: str, key: str, fact: Bound | None) -> None:
        label = f"{owner}:{key}:{_value(fact.value if fact else None)}"
        result.add(label)
        if fact:
            result.add(f"evidence:{label}:{_source(fact)}")

    if isinstance(state.city, Bound):
        field("profile", "city", state.city)
    plan = next(iter(state.opportunities.values()), {}) if len(state.opportunities) == 1 else {}
    for name in plan.keys() | {
        "budget_max",
        "payment_method",
        "monthly_payment",
        "financing_duration",
    }:
        field("plan", name, plan.get(name))
    for fields in state.vehicles.values():
        if "model" not in fields:
            continue
        model = fields["model"].value
        result.add(f"vehicle:{model}")
        for name in fields.keys() | {"budget_max"}:
            field(f"vehicle:{model}", name, fields.get(name))
    for quote in state.quotations.values():
        vehicle = quote.request.vehicle_id
        fields = state.vehicles.get(vehicle, {})
        if "model" not in fields:
            continue
        model = fields["model"].value
        result.add(f"quote:{model}:{quote.status}")
        if state.vehicle_owners[vehicle] == quote.request.opportunity_id:
            result.add(f"quote_owner:{model}:{_source(quote.request)}")
        if quote.resolution:
            result.add(f"quote_resolution:{model}:{_source(quote.resolution)}")
    for signal in state.active_signals:
        result.add(f"signal:{signal.kind}:{signal.source_message_id}")
        result.add(f"signal:{signal.kind}:{_source(signal)}")
    for conflict in state.conflicts:
        result.add(f"conflict:{conflict.field}:{_value(conflict.value)}")
    result.update(f"draft:{action}" for action in state.drafts)
    return result


def failures(checks: tuple[str, ...], state: CustomerState) -> list[str]:
    actual = observed(state)
    return [
        check for check in checks if (check.removeprefix("!") in actual) == check.startswith("!")
    ]
