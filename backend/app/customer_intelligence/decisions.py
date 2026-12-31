from decimal import Decimal

from app.customer_intelligence.evidence import FUNDING, Bound
from app.customer_intelligence.state import CustomerState

_INTENT = {
    "general_inquiry": 3,
    "vehicle_comparison": 8,
    "pricing_request": 12,
    "financing_inquiry": 14,
    "quotation_request": 18,
    "test_drive_request": 22,
    "negotiation": 26,
    "ready_to_purchase": 30,
}
_TIMELINE = {
    "within_7_days": 25,
    "within_30_days": 20,
    "within_90_days": 12,
    "over_90_days": 5,
    "deferred": 0,
}


def _specificity(fields: dict[str, Bound]) -> int:
    if "is_competitor" in fields and fields["is_competitor"].value:
        return 0
    score = 4 * ("brand" in fields)
    if "model" in fields:
        score += 7 + 4 * bool(
            fields.keys() & {"fuel_type", "transmission", "trim", "color", "desired_options"}
        )
    return score


def _finance(fields: dict[str, Bound], signals: list[Bound]) -> int:
    funding = next((s.kind for s in reversed(signals) if s.kind in FUNDING), None)
    points = 10 * any(
        Decimal(fields[name].value) > 0 for name in ("budget_min", "budget_max") if name in fields
    )
    if funding != "financing_blocked":
        points += 5 * ("payment_method" in fields)
        terms = fields.keys() & {"monthly_payment", "financing_duration", "down_payment"}
        points += 5 * bool(terms or funding)
    return points


def _opportunity_score(state: CustomerState, owner: str, signals: list[Bound]) -> int:
    lost = any(s.kind == "no_longer_interested" and not s.vehicle_id for s in signals)
    if lost and not any(s.kind in _INTENT and s.kind != "general_inquiry" for s in signals):
        return 0
    intent = max((_INTENT.get(s.kind, 0) for s in signals), default=0)
    engaged = {s.source_message_id for s in signals if s.kind in _INTENT or s.kind == "engaged"}
    engagement = (0, 3, 6, 10)[min(len(engaged), 3)]
    timeline = next((_TIMELINE[s.kind] for s in reversed(signals) if s.kind in _TIMELINE), 0)
    plan = state.opportunities[owner]
    options = [_finance(plan, [s for s in signals if not s.vehicle_id])]
    for vehicle, fields in state.vehicles.items():
        if state.vehicle_owners[vehicle] != owner:
            continue
        scoped = [s for s in signals if s.vehicle_id in (None, vehicle)]
        if any(
            s.kind == "no_longer_interested" and s.vehicle_id == vehicle for s in scoped
        ) and not any(
            s.vehicle_id == vehicle and s.kind in _INTENT and s.kind != "general_inquiry"
            for s in scoped
        ):
            continue
        options.append(_specificity(fields) + _finance(plan | fields, scoped))
    return intent + engagement + timeline + max(options)


def lead_score(state: CustomerState, opportunity_id: str | None = None) -> int:
    """Score each plan independently. The contact score is its strongest current plan."""
    signals = state.active_signals
    return max(
        (
            _opportunity_score(state, owner, [s for s in signals if s.opportunity_id == owner])
            for owner in state.opportunities
            if opportunity_id is None or owner == opportunity_id
        ),
        default=0,
    )


_EVENT_DESCRIPTIONS = {
    "general_inquiry": "Requested information",
    "pricing_request": "Asked for a price",
    "financing_inquiry": "Asked about financing",
    "financing_blocked": "Customer reports financing declined",
    "financing_approved": "Customer reports financing approved",
    "deferred": "Purchase deferred",
    "ready_to_purchase": "Ready to purchase",
}


def _details(fields: dict[str, Bound]) -> str:
    values = {name: fact.value for name, fact in fields.items()}
    details = []
    if "model" in values or "brand" in values:
        details.append(f"{values.get('brand', '')} {values.get('model', '')}".strip())
    if "fuel_type" in values:
        details.append(str(values["fuel_type"]))
    if "transmission" in values:
        details.append(f"{values['transmission']} transmission")
    for name, prefix in (
        ("budget_min", "budget from"),
        ("budget_max", "budget up to"),
        ("down_payment", "down payment"),
    ):
        if name in values:
            details.append(f"{prefix} {Decimal(values[name]):,} MAD")
    if "payment_method" in values:
        details.append(str(values["payment_method"]))
    if "monthly_payment" in values:
        details.append(f"{Decimal(values['monthly_payment']):,} MAD/month")
    if "financing_duration" in values:
        details.append(f"{values['financing_duration']} months")
    if "has_trade_in" in values:
        details.append("with trade-in" if values["has_trade_in"] else "no trade-in")
    for name in (
        "trim",
        "color",
        "desired_options",
        "purchase_timeline",
        "purchase_motivation",
        "intended_usage",
        "quantity",
        "financing_application_status",
        "eligibility_support",
        "customer_reported_progress",
        "salesperson_reported_progress",
        "decision_maker",
        "interest_level",
        "is_competitor",
        "sales_stage",
    ):
        if name in values:
            value = values[name]
            label = "customer-reported stage" if name == "sales_stage" else name.replace("_", " ")
            details.append(f"{label}: {', '.join(value) if isinstance(value, list) else value}")
    return ", ".join(details)


def customer_summary(state: CustomerState) -> str:
    """Render current values only, never model prose, raw messages or disputed proposals."""
    lines = []
    if state.city and state.city.value:
        lines.append(f"City: {state.city.value}")
    for name, item in state.profile.items():
        if name not in {"city", "email"}:
            lines.append(f"{name.replace('_', ' ').capitalize()}: {item.value}")
    for owner, plan in state.opportunities.items():
        if plan:
            lines.append(f"Purchase: {_details(plan)}")
        for vehicle, fields in state.vehicles.items():
            if fields and state.vehicle_owners[vehicle] == owner:
                lines.append(f"Vehicle: {_details(fields)}")
        for quote in state.quotations.values():
            if quote.request.opportunity_id != owner:
                continue
            model = state.vehicles.get(quote.request.vehicle_id, {}).get("model")
            target = f" ({model.value})" if model else ""
            lines.append(f"Quotation{target}: {quote.status}")
    for action, directive in state.directives.items():
        allowed = "requested" if directive.kind == "call_requested" else "allowed"
        lines.append(f"{action.capitalize()}: {allowed if state.permission(action) else 'refused'}")
    for item in state.events.values():
        if item in state.directives.values() or not state.is_current(item):
            continue
        label = _EVENT_DESCRIPTIONS.get(item.kind, item.kind.replace("_", " ").capitalize())
        event = item.operation.event
        detail = getattr(event, "content", None) or getattr(event, "appointment_action", None)
        lines.append(f"{label}: {detail}" if detail else label)
    return "\n".join(lines)
