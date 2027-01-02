"""Score exact owned observations and their public projection independently."""

import json
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import chain

from app.customer_intelligence.evidence import Bound
from app.customer_intelligence.fiche_schemas import ClientFiche
from evaluation.fiche_cases import FicheCase

MONEY = {"budget_min", "budget_max", "down_payment", "monthly_payment"}
CATEGORIES = {
    "personal": {
        "first_name",
        "last_name",
        "city",
        "profession",
        "company_name",
        "neighborhood",
        "customer_type",
        "preferred_language",
        "preferred_contact_time",
        "current_vehicle",
        "notes",
    },
    "vehicles_opportunities": {
        "opportunity",
        "vehicle",
        "model",
        "quantity",
        "trim",
        "intended_usage",
        "brand",
        "color",
        "desired_options",
        "fuel_type",
        "transmission",
        "is_competitor",
        "interest_level",
    },
    "financing": MONEY | {"payment_method", "financing_duration", "financing_application_status"},
    "banking_eligibility": {
        "bank_relationship",
        "bank_account_activity",
        "eligibility_support",
        "lender_decision",
        "financing_eligibility",
    },
    "intention_progress": {
        "ready_to_purchase",
        "within_7_days",
        "within_30_days",
        "within_90_days",
        "over_90_days",
        "deferred",
        "purchase_timeline",
        "purchase_motivation",
        "decision_maker",
        "has_trade_in",
        "customer_reported_progress",
        "salesperson_reported_progress",
        "sales_stage",
        "reported_sales_stage",
    },
}


def value_key(field: str, value, currency: str | None = None) -> str:
    if field in MONEY and currency == "MAD" and value is not None:
        return f"MAD:{Decimal(value).normalize():f}"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class Mark:
    turn: int
    owner: str
    field: str
    value: str
    qualifier: str = "explicit"


def expectation(
    case: FicheCase,
    through: int | None = None,
    *,
    protected_city: bool = False,
) -> tuple[list[Mark], list[Mark]]:
    """Build expected ledger additions and effective API facts from frozen labels."""
    through = len(case.turns) if through is None else through
    extracted = []
    fields = {}
    for item in case.expected:
        if item.turn > through:
            continue
        value = value_key(item.field, item.value, "MAD")
        mark = Mark(
            item.turn,
            item.owner,
            item.field,
            value,
            "question" if item.field == "unanswered_question" else "explicit",
        )
        extracted.append(
            replace(mark, qualifier=f"correct:{item.corrects}") if item.corrects else mark
        )
        # The current fiche exposes the latest call directive; both receipts remain in history.
        key = (
            item.owner,
            "call_directive" if item.field in {"call_requested", "call_refused"} else item.field,
        )
        if item.disputed or (
            protected_city
            and item.field == "city"
            and key in fields
            and fields[key].value != mark.value
        ):
            fields[key] = replace(fields[key], qualifier="disputed")
        else:
            fields[key] = mark
    if case.manual_city and case.manual_city[0] <= through:
        fields["profile", "city"] = Mark(
            0,
            "profile",
            "city",
            value_key("city", case.manual_city[1]),
            "manual_override",
        )
    return extracted, list(fields.values())


def extraction_marks(items: dict[str, Bound], turns: dict[str, int]) -> list[Mark]:
    """Use committed, admitted operations, including disputes and superseded values."""

    def turn(item: Bound) -> int:
        return turns[item.source_message_id]

    plans = {
        key: f"p{turn(item)}"
        for key, item in items.items()
        if item.operation.operation == "create_opportunity"
    }
    vehicles = {
        key: item.operation.evidence
        for key, item in items.items()
        if item.operation.operation == "create_vehicle"
    }
    identified = {item.vehicle_id for item in items.values() if item.field == "model"}
    marks = []
    for key, item in items.items():
        op = item.operation
        plan = plans.get(item.opportunity_id, "unresolved") if item.opportunity_id else "profile"
        owner = f"{plan}/{vehicles.get(item.vehicle_id, 'unresolved')}" if item.vehicle_id else plan
        if key in plans:
            marks.append(Mark(turn(item), plans[key], "opportunity", "null"))
            continue
        if key in vehicles and key not in identified:
            marks.append(Mark(turn(item), f"{plan}/{vehicles[key]}", "vehicle", "null"))
            continue
        if key in vehicles:
            continue  # A named declaration is scored via its admitted model fact.
        field = item.field or item.kind or op.operation
        value = item.value if item.field else getattr(getattr(op, "event", None), "content", None)
        qualifier = (
            "inferred"
            if op.basis == "inferred"
            else {
                "asserted": "explicit",
                "question": "question",
                "planned": "planned",
            }[op.modality]
        )
        if op.operation in {"correct_fact", "correct_event"}:
            prior = items.get(op.target_operation_id)
            qualifier = f"correct:{turn(prior) if prior else 'unknown'}"
        marks.append(
            Mark(
                turn(item),
                owner,
                field,
                value_key(field, value, getattr(getattr(op, "fact", None), "currency", None)),
                qualifier,
            )
        )
    return marks


def _source_turn(evidence, turns: dict[str, int]) -> int:
    return turns.get(str(evidence.message_id), -1) if evidence else 0


def _fiche_owners(fiche: ClientFiche, turns: dict[str, int]) -> dict:
    owners = {("conversation", str(fiche.conversation_id), None): "profile"}
    for plan in fiche.opportunities:
        label = f"p{_source_turn(plan.evidence, turns)}"
        owners["opportunity", plan.id, None] = label
        for vehicle in plan.vehicles:
            owners["vehicle", vehicle.id, plan.id] = f"{label}/{vehicle.evidence.excerpt}"
    return owners


def _fiche_groups(fiche: ClientFiche, owners: dict):
    yield "profile", fiche.profile
    yield "profile", fiche.follow_up_fields
    for plan in fiche.opportunities:
        for group in (plan, *plan.vehicles):
            owner = (
                owners["opportunity", plan.id, None]
                if group is plan
                else owners["vehicle", group.id, plan.id]
            )
            for fields in (group.fields, group.financing, group.follow_up_fields):
                yield owner, fields


def fiche_marks(fiche: ClientFiche, turns: dict[str, int]) -> list[Mark]:
    owners = _fiche_owners(fiche, turns)

    def turn(evidence) -> int:
        return _source_turn(evidence, turns)

    marks = []
    for plan in fiche.opportunities:
        marks.append(
            Mark(turn(plan.evidence), owners["opportunity", plan.id, None], "opportunity", "null")
        )
        for vehicle in plan.vehicles:
            if not any(
                field.field == "model" and field.value is not None for field in vehicle.fields
            ):
                marks.append(
                    Mark(
                        turn(vehicle.evidence),
                        owners["vehicle", vehicle.id, plan.id],
                        "vehicle",
                        "null",
                    )
                )
    for container, fields in _fiche_groups(fiche, owners):
        for field in fields:
            if field.value is None and not field.locked:
                continue
            owner = owners.get(
                (field.owner.kind, field.owner.id, field.owner.opportunity_id), "unresolved"
            )
            if owner != container:
                owner = f"{owner} in {container}"
            marks.append(
                Mark(
                    turn(field.evidence),
                    owner,
                    field.field,
                    value_key(field.field, field.value, field.currency),
                    field.status,
                )
            )
    events = chain(
        fiche.qualification,
        fiche.sales_progress,
        fiche.follow_up,
        fiche.unanswered_questions,
        fiche.other_events,
        (quote.request for quote in fiche.quotations),
        (quote.outcome for quote in fiche.quotations if quote.outcome),
    )
    marks.extend(
        Mark(
            turn(item.evidence),
            owners.get((item.owner.kind, item.owner.id, item.owner.opportunity_id), "unresolved"),
            item.kind,
            value_key(item.kind, item.content),
            item.evidence.mode,
        )
        for item in events
    )
    return marks


def history_checks(
    case: FicheCase, fiche: ClientFiche, turns: dict[str, int], index: int
) -> dict[str, bool]:
    """Grade the committed dispute/correction links independently of final field values."""
    owners = _fiche_owners(fiche, turns)
    fields = {(owner, f.field): f for owner, group in _fiche_groups(fiche, owners) for f in group}
    history = {change.id: change for change in fiche.history}
    checks = {}
    for item in case.expected:
        if item.turn != index or not (item.disputed or item.corrects):
            continue
        key = (item.owner, item.field)
        field = fields.get(key)
        observation = next(
            (
                change
                for change in history.values()
                if field
                and change.field_id == field.id
                and change.owner == field.owner
                and _source_turn(change.evidence, turns) == item.turn
                and change.fact
                and value_key(item.field, change.fact.value, change.fact.currency)
                == value_key(item.field, item.value, "MAD")
            ),
            None,
        )
        if item.disputed:
            checks[f"{item.owner}/{item.field}:dispute"] = bool(
                observation
                and observation.action == "set_fact"
                and observation.status == "disputed"
                and observation.target_id is None
                and observation.id in field.conflicting_observation_ids
            )
        else:
            prior = history.get(observation.target_id) if observation else None
            checks[f"{item.owner}/{item.field}:correction"] = bool(
                observation
                and observation.action == "correct_fact"
                and prior
                and prior.field_id == field.id
                and prior.owner == field.owner
                and _source_turn(prior.evidence, turns) == item.corrects
                and observation.previous
                and observation.previous.observation_id == prior.id
                and observation.result
                and observation.result.observation_id == observation.id
            )
    return checks


def differences(expected: list[Mark], actual: list[Mark]) -> dict:
    wanted, found = Counter(expected), Counter(actual)
    return {
        "matched": list((wanted & found).elements()),
        "missing": list((wanted - found).elements()),
        "unexpected": list((found - wanted).elements()),
    }


# Reviewed equivalents for the frozen synthetic conversation. Match the whole
# mark so credit cannot transfer to another owner, source turn or evidence state.
def reviewed_wording_differences(case: FicheCase, expected: list[Mark], actual: list[Mark]) -> dict:
    if case.name != "fiche-finance-holdout":
        return differences(expected, actual)
    equivalents = {}
    for turn, field, wanted, found in (
        (2, "eligibility_support", "عندي شهادة عمل", "شهادة عمل"),
        (5, "salesperson_reported_progress", "J’ai enregistré la commande",
         "J’ai enregistré la commande dans notre registre"),
    ):
        expected_mark = Mark(turn, "p2", field, value_key(field, wanted))
        actual_mark = replace(expected_mark, value=value_key(field, found))
        if expected_mark in expected:
            equivalents[actual_mark] = expected_mark
    return differences(expected, [equivalents.get(mark, mark) for mark in actual])


def _wording_key(mark: Mark) -> Mark:
    """Ignore leading French articles only on descriptive labels."""
    if mark.field not in {"profession", "intended_usage"}:
        return mark
    value = json.loads(mark.value)
    if isinstance(value, str):
        article, _, noun = value.partition(" ")
        if article.casefold() in {"le", "la", "les"} and noun:
            return replace(mark, value=value_key(mark.field, noun))
    return mark


def metrics(comparisons: list[tuple[list[Mark], list[Mark]]]) -> dict:
    def scores(fields: set[str]) -> dict:
        totals = {}
        for name, project in (
            ("exact", lambda mark: mark),
            ("article_normalized", _wording_key),
            ("value", lambda mark: (mark.turn, mark.field, mark.value)),
            ("ownership", lambda mark: (mark.turn, mark.field, mark.owner)),
        ):
            tp = fp = fn = 0
            for expected, actual in comparisons:
                wanted = Counter(project(mark) for mark in expected if mark.field in fields)
                found = Counter(project(mark) for mark in actual if mark.field in fields)
                tp += (wanted & found).total()
                fp += (found - wanted).total()
                fn += (wanted - found).total()
            totals[name] = {
                "correct": tp,
                "unexpected": fp,
                "missing": fn,
                "precision": [tp, tp + fp],
                "recall": [tp, tp + fn],
            }
        return totals

    observed = {mark.field for pair in comparisons for side in pair for mark in side}
    known = set().union(*CATEGORIES.values())
    return {
        "overall": scores(observed),
        "by_field": {field: scores({field}) for field in sorted(known | observed)},
        "by_category": {name: scores(fields) for name, fields in CATEGORIES.items()}
        | {"other": scores(observed - known)},
    }
