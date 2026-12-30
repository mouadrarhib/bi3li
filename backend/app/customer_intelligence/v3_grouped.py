"""Opt-in V3 candidate. Only this adapter can assign local references."""

import json
from dataclasses import replace

from app.customer_intelligence.contract import MAX_COMPLETION_BYTES, Proposals, _unique_object
from app.customer_intelligence.provider import Completion, DeepSeekExtractor, ExtractionInput
from app.customer_intelligence.schemas import MAX_OPERATIONS
from app.customer_intelligence.v3 import _ITEM, Compilation, adapt
from app.customer_intelligence.v3_context import Snapshot, snapshot
from app.customer_intelligence.v3_prompt import V3_PROMPT
from app.customer_intelligence.v3_schema import PLAN_FIELDS, VEHICLE_FIELDS, Envelope
from app.customer_intelligence.views import reference_catalog

# Share the unchanged vocabulary, evidence rules and correction instructions.
_head, _, _tail = V3_PROMPT.partition("Example items:")
GROUPED_PROMPT = (
    _head
    + """New owners contain items. Never invent IDs or local references.
Opportunity items: its facts/events and new vehicles. Vehicle items: its facts/events.
Put money and inquiries directly under their actual owner. Never give children on.
Examples:
{"type":"opportunity","q":"QUOTE","by":"customer","mode":"asserted","p":0.96,"items":[{"type":"vehicle","model":"MENTION","cat":"c1","by":"customer","mode":"asserted","p":0.96},{"type":"fact","field":"down_payment","value":20000,"currency":"MAD","q":"QUOTE","by":"customer","mode":"asserted","p":0.96}]}
{"type":"vehicle","on":"o1","model":"MENTION","by":"customer","mode":"asserted","p":0.96,"items":[{"type":"event","kind":"general_inquiry","q":"QUOTE","by":"customer","mode":"question","p":0.95}]}
Existing owners only: top-level on:oN or on:vN from input. Single first vehicle may omit on.
Switch: new vehicle on existing opportunity, not rename. Name unnamed vehicle on:vN.
New shared or separate plans: opportunity with nested items. One vehicle per mention,
model exact literal even past or question mentions; cat only for clear catalog match.
Unnamed: model:null with q. Unique declaration quote or start character offset.
Identity implies no interest or rejection. Explicit rejection=no_longer_interested.
Keep profile, consent and revisions top-level. Correct model via vehicle correct:fN.
"""
    + "Fact: field,value"
    + _tail.split("Fact: field,value", 1)[1].replace(
        "vehicle_comparison: vehicles:[v1,v2] instead of on.",
        """For a new quotation_request nest same-turn quotation outcomes in items without quote.
vehicle_comparison: vehicles lists only compared prior vN or inline new vehicle objects.
For inline members nest comparison inside a new opportunity or use on:oN for existing plan.""",
    )
)


class _Grouping:
    def __init__(self, items: list[object]):
        self.flat: list[dict] = []
        self.paths: list[str] = []
        self.standalone = sum(
            isinstance(i, dict) and i.get("type") == "vehicle" for i in items
        ) == 1 and not any(isinstance(i, dict) and i.get("type") == "opportunity" for i in items)

    def append(self, item: dict, path: str) -> str:
        self.flat.append(item)
        self.paths.append(path)
        return f"n{len(self.flat)}"

    def visit(self, raw: object, path: str, parent: str = "", owner: str = "") -> str:
        # Roll back only a structurally invalid branch, preserving independent opt-outs.
        start = len(self.flat)
        try:
            return self._node(raw, path, parent, owner)
        except (ValueError, TypeError, KeyError):
            del self.flat[start:]
            del self.paths[start:]
            return self.append({}, path)

    def _node(self, raw: object, path: str, parent: str, owner: str) -> str:
        if not isinstance(raw, dict):
            raise TypeError
        item = raw.copy()
        category = item["type"]
        kind = item.get("kind")
        field = item.get("field")
        on = item.get("on")
        if "on" in item and (
            parent or "correct" in item or not isinstance(on, str) or not on.startswith(("o", "v"))
        ):
            raise ValueError
        if "quote" in item and item["quote"] != "new" and not str(item["quote"]).startswith("q"):
            raise ValueError
        if parent:
            if "correct" in item or category not in ("vehicle", "fact", "event"):
                raise ValueError
            if parent == "quote":
                if kind not in ("quotation_delivered", "quotation_withdrawn") or "quote" in item:
                    raise ValueError
                item["quote"] = owner
            elif kind == "vehicle_comparison":
                if parent != "opportunity":
                    raise ValueError
            else:
                if parent == "vehicle" and (category == "vehicle" or field in PLAN_FIELDS):
                    raise ValueError
                if parent == "opportunity" and field in VEHICLE_FIELDS:
                    raise ValueError
                if item.get("quote", "new") != "new":
                    raise ValueError
                item["on"] = owner
        elif not on and "correct" not in item:
            if field in PLAN_FIELDS or field in VEHICLE_FIELDS:
                raise ValueError
            if category == "vehicle" and not self.standalone:
                raise ValueError
        if field in PLAN_FIELDS and on and on.startswith("v"):
            raise ValueError
        if kind == "vehicle_comparison":
            members = item["vehicles"]
            if not isinstance(members, list) or not 2 <= len(members) <= 8:
                raise ValueError
            plan = owner or item.pop("on", None)
            if on and not on.startswith("o"):
                raise ValueError
            refs = []
            for i, member in enumerate(members):
                if isinstance(member, str) and member.startswith("v") and not parent:
                    refs.append(member)
                elif isinstance(member, dict) and member.get("type") == "vehicle" and plan:
                    refs.append(self._node(member, f"{path}/vehicles/{i}", "opportunity", plan))
                else:
                    raise ValueError
            if on and all(r.startswith("v") for r in refs):
                raise ValueError
            item["vehicles"] = refs
        children = item.pop("items", [])
        child_owner = (
            "quote" if kind == "quotation_request" and item.get("quote") == "new" else category
        )
        if "items" in raw and (
            child_owner not in ("opportunity", "vehicle", "quote")
            or not isinstance(children, list)
            or "correct" in item
            or (on and on.startswith("v") and category == "vehicle")
        ):
            raise ValueError
        _ITEM.validate_json(json.dumps(item, allow_nan=False))
        alias = self.append(item, path)
        for i, child in enumerate(children):
            self.visit(child, f"{path}/items/{i}", child_owner, alias)
        return alias


def _flatten(raw: str) -> _Grouping:
    if len(raw.encode()) > MAX_COMPLETION_BYTES:
        raise ValueError
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or type(data.get("v")) is not int:
        raise ValueError
    envelope = Envelope.model_validate(data)
    group = _Grouping(envelope.items)
    for i, node in enumerate(envelope.items):
        group.visit(node, f"/items/{i}")
    if len(group.flat) > MAX_OPERATIONS:
        raise ValueError
    return group


def schema_valid(raw: str) -> bool:
    try:
        return all(_flatten(raw).flat)
    except (ValueError, TypeError, RecursionError):
        return False


def adapt_grouped(raw: str, source: Snapshot) -> Compilation:
    try:
        group = _flatten(raw)
        internal = json.dumps(
            {"v": 3, "items": group.flat}, ensure_ascii=False, separators=(",", ":")
        )
        return replace(adapt(internal, source), paths=tuple(group.paths))
    except (ValueError, TypeError, RecursionError):
        return Compilation(Proposals(issues=("invalid_grouped_v3",)), paths=())


class GroupedExtractor(DeepSeekExtractor):
    """Explicit evaluation dependency, never selected from a completion or by default."""

    def complete(self, source: ExtractionInput) -> Completion:
        if self.extraction_version != 3:
            raise ValueError("Grouped extraction requires V3")
        bound = snapshot(
            source.message,
            source.history,
            reference_catalog(source.state),
            [v.model_dump(mode="json") for v in source.vehicle_catalog],
        )
        response = self.complete_json(GROUPED_PROMPT, bound.context, max_tokens=8192)
        return replace(response, adapted=adapt_grouped(response.raw_json, bound))
