"""Compile semantic observations into untrusted V2 proposals, never accepted state."""

import json
from dataclasses import dataclass, replace

from pydantic import TypeAdapter

from app.customer_intelligence.contract import (
    MAX_COMPLETION_BYTES,
    Proposals,
    _unique_object,
    parse_output,
)
from app.customer_intelligence.evidence import CONTACT, FUNDING, TIMELINE
from app.customer_intelligence.schemas import MAX_OPERATIONS
from app.customer_intelligence.v3_context import Snapshot
from app.customer_intelligence.v3_schema import PLAN_FIELDS, VEHICLE_FIELDS, Envelope, Item

_ITEM = TypeAdapter(Item)


def _compatible_event(old: dict, new: dict) -> bool:
    kinds = {old["kind"], new["kind"]}
    if kinds <= CONTACT:
        return old.get("action", "call") == new.get("action", "call")
    if len(kinds) == 1:
        return all(old.get(k) == new.get(k) for k in ("action", "appointment_action"))
    return any(
        kinds <= group
        for group in (
            TIMELINE,
            FUNDING,
            {"general_inquiry", "pricing_request", "financing_inquiry", "unanswered_question"},
            {"appointment_proposed", "agreed_appointment"},
        )
    ) and old.get("appointment_action") == new.get("appointment_action")


@dataclass(frozen=True, repr=False)
class Compilation:
    proposals: Proposals
    origins: tuple[tuple[str, ...], ...] | None = None
    wire: str | None = None
    paths: tuple[str, ...] | None = None

    def rejected(self, keys: dict[str, str]) -> list[int] | None:
        if self.origins is None:
            return None
        return [
            i
            for i, aliases in enumerate(self.origins)
            if not aliases or any(alias not in keys for alias in aliases)
        ]


def _scope(opportunity, vehicle=None) -> dict:
    result = {"opportunity_id": opportunity}
    if vehicle is not None:
        result["vehicle_id"] = vehicle
    return result


class _Compiler:
    def __init__(self, source: Snapshot, items: list[object]):
        self.source = source
        # Count even malformed declarations. Never re-parent an ambiguous sibling
        # because a competing declaration happened to fail validation.
        declarations = [item.get("type") for item in items if isinstance(item, dict)]
        self.empty = not source.owners and not any(h.startswith("o") for h in source.entities)
        self.vehicle_count = declarations.count("vehicle")
        self.plan_count = declarations.count("opportunity")
        self.first_vehicle = self.empty and self.vehicle_count == 1 and not self.plan_count
        self.scopes = {}
        self.quotes = {}
        for h, key in source.entities.items():
            if h.startswith("o"):
                self.scopes[h] = _scope(key)
            elif h.startswith("v"):
                self.scopes[h] = _scope(source.owners[key], key)
            elif h.startswith("q"):
                owner = source.quotes[key]
                self.quotes[h] = (key, _scope(owner["opportunity_id"], owner["vehicle_id"]))

    def _implicit_scope(self, category: str, item: dict) -> dict:
        """Only earlier local declarations of the required owner type are candidates."""
        if not self.empty or self.plan_count > 1 or "correct" in item:
            return {}
        field = item.get("field")
        if category == "vehicle" or field in PLAN_FIELDS:
            if self.plan_count == 1:
                return next((s for s in self.scopes.values() if "vehicle_id" not in s), {})
            if self.first_vehicle and self.scopes:
                return _scope(next(iter(self.scopes.values()))["opportunity_id"])
        if field in VEHICLE_FIELDS and self.vehicle_count == 1:
            return next((s for s in self.scopes.values() if "vehicle_id" in s), {})
        return {}

    def compile(self, alias: str, item: dict) -> list[dict]:
        message = self.source.message
        category = item.pop("type")
        model = item.pop("model", None)
        if model is not None:
            item.setdefault("q", model)
            if item["q"] not in message.text:
                raise ValueError("Vehicle quote is not verbatim")
        op = message.model_dump(include={"source_message_id", "source_part", "revision"})
        mode = item.pop("mode")
        if mode == "inferred" and item.get("field") == "interest_level":
            # A purchase inquiry is evidence of intent, without an intensity rating.
            return []
        op.update(
            operation_id=alias,
            subject=item.pop("by"),
            confidence_score=item.pop("p"),
            evidence=item.pop("q"),
            modality="asserted" if mode == "inferred" else mode,
            basis="inferred" if mode == "inferred" else "confirmed",
        )
        if ctx := item.pop("ctx", None):
            op["context_sources"] = [self.source.history[h] for h in ctx]
        if category in {"clear", "resolve", "retract"}:
            op["target_operation_id"] = self.source.entities[item["target"]]
            if category == "resolve":
                return [op | {"operation": "resolve_event", "resolution": item["resolution"]}]
            return [op | {"operation": "clear_fact" if category == "clear" else "retract"}]

        on = item.pop("on", None)
        scope = self.scopes[on] if on else self._implicit_scope(category, item)
        # A vehicle can anchor evidence for its parent purchase. Resolve only
        # the explicit level, never guess a purchase from the number of vehicles.
        level = item.pop("owner_level", None)
        if level is not None:
            if item.get("field") not in {
                "payment_method", "budget_min", "budget_max", "down_payment", "monthly_payment",
                "financing_duration", "eligibility_support", "intended_usage",
            } and item.get("kind") not in TIMELINE:
                raise ValueError("Owner level is unsupported for this observation")
            if not on or "correct" in item:
                raise ValueError("An explicit owner level needs a direct anchor")
            if level == "purchase":
                scope = _scope(scope["opportunity_id"])
            elif "vehicle_id" not in scope:
                raise ValueError("A purchase cannot identify a specific vehicle")
        revision = item.pop("revision_basis", None)
        if revision == "assertion":
            # A bare assertion cannot supersede another city.
            item.pop("correct", None)
        elif revision and "correct" not in item:
            raise ValueError("City replacement requires the current fact handle")
        local = {"local": alias}
        result = []
        if category == "vehicle" and (item.get("correct") or (on and on.startswith("v"))):
            if not model or "start" in item:
                raise ValueError("An existing vehicle needs a literal model observation")
            if on and any(
                fact.get("field") == "model" and fact.get("vehicle_id") == scope["vehicle_id"]
                for prior in self.source.prior.values()
                if (fact := prior.get("fact"))
            ):
                raise ValueError("An existing model requires an explicit correction")
            item["field"] = "model"
            category = "fact"
        if category in {"opportunity", "vehicle"}:
            declaration = op.copy()
            if "start" in item:
                declaration["evidence_start"] = item.pop("start")
            if category == "opportunity":
                self.scopes[alias] = _scope(local)
                return [declaration | {"operation": "create_opportunity"}]
            if model and model != op["evidence"]:
                # Keep the full citation on the fact, and anchor identity at the literal
                # mention so two models in one sentence remain distinct declarations.
                quote = op["evidence"]
                start = declaration.get("evidence_start", message.text.index(quote))
                offset = quote.index(model)
                if (
                    not message.text.startswith(quote, start)
                    or ("evidence_start" not in declaration and message.text.rfind(quote) != start)
                    or quote.rfind(model) != offset
                ):
                    raise ValueError("Ambiguous or invalid vehicle span")
                declaration.update(evidence=model, evidence_start=start + offset)
            if "vehicle_id" in scope:
                raise ValueError("Vehicle parent must be an opportunity")
            if not scope:
                if not self.first_vehicle:
                    raise ValueError("Explicit vehicle owner required")
                parent = alias + "p"
                result.append(
                    declaration | {"operation": "create_opportunity", "operation_id": parent}
                )
                scope = _scope({"local": parent})
            if item.get("cat") and item["cat"] not in self.source.entities:
                raise ValueError("Unknown catalog vehicle")
            result.append(declaration | {"operation": "create_vehicle"} | scope)
            scope = self.scopes[alias] = _scope(scope["opportunity_id"], local)
            if model is None:
                return result
            op["operation_id"] = alias + "m"
            item["field"] = "model"
            category = "fact"

        payload = category
        op["operation"] = "set_fact" if payload == "fact" else "record_event"
        if correct := item.pop("correct", None):
            if on:
                raise ValueError("Correction scope belongs to the target")
            key = self.source.entities[correct]
            old = self.source.prior[key][payload]
            if self.source.prior[key]["subject"] != op["subject"]:
                raise ValueError("Correction subject changed")
            if payload == "fact" and old["field"] != item["field"]:
                raise ValueError("Correction field changed")
            if payload == "event" and not _compatible_event(old, item):
                raise ValueError("Incompatible event correction")
            op.update(operation="correct_" + payload, target_operation_id=key)
            scope = {k: old[k] for k in ("opportunity_id", "vehicle_id") if k in old}

        if "vehicles" in item:
            targets = [self.scopes[h] for h in item.pop("vehicles")]
            item["vehicle_ids"] = [s["vehicle_id"] for s in targets]
            parent = _scope(targets[0]["opportunity_id"])
            if scope and scope != parent:
                raise ValueError("Comparison owner changed")
            scope = parent
        if quote := item.pop("quote", None):
            if quote == "new":
                item["quotation_id"] = {"create": "quotation"}
                self.quotes[alias] = (local, scope)
            else:
                item["quotation_id"], owner = self.quotes[quote]
                if scope and scope != owner:
                    raise ValueError("Quotation owner changed")
                scope = owner
            if correct and item["quotation_id"] != old.get("quotation_id"):
                raise ValueError("Quotation identity changed")
        if item.get("field") == "model":
            item["value"] = model
            if cat := item.pop("cat", None):
                item["catalog_vehicle_id"] = self.source.entities[cat]
        if "currency" in item:
            item["currency_source_message_id"] = message.source_message_id
        if on and item.get("field") in PLAN_FIELDS:
            # `on` identifies the anchor. These fields belong to its sole plan.
            scope = _scope(scope["opportunity_id"])
        result.append(op | {payload: item | scope})
        return result


def adapt(raw: str, source: Snapshot) -> Compilation:
    """Reject broken envelopes. As in V2, quarantine bad siblings without losing opt-outs."""
    invalid = Compilation(Proposals(issues=("invalid_v3",)))
    try:
        if len(raw.encode()) > MAX_COMPLETION_BYTES:
            return invalid
        data = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or type(data.get("v")) is not int:
            return invalid
        parsed = Envelope.model_validate(data)
        compiler = _Compiler(source, parsed.items)
        operations = []
        origins = []
        issues = []
        for i, item in enumerate(parsed.items):
            try:
                claim = _ITEM.validate_json(json.dumps(item, allow_nan=False))
                compiled = compiler.compile(
                    f"n{i + 1}", claim.model_dump(mode="json", exclude_none=True)
                )
            except (KeyError, ValueError) as error:
                code = "invalid_reference" if isinstance(error, KeyError) else "invalid_v3_item"
                issues.append(f"items[{i}]:{code}")
                origins.append(())
                continue
            operations.extend(compiled)
            origins.append(tuple(op["operation_id"] for op in compiled))
            if len(operations) > MAX_OPERATIONS:
                return invalid
        wire = json.dumps(
            {"schema_version": "2", "operations": operations},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        proposals = parse_output(wire, source.message)
        if issues:
            proposals = replace(proposals, issues=tuple(issues) + proposals.issues)
        return Compilation(proposals, tuple(origins), None if proposals.issues else wire)
    except json.JSONDecodeError:
        return Compilation(Proposals(issues=("invalid_json",)))
    except (ValueError, RecursionError):
        return invalid
