"""Short references are local to a single extraction snapshot, never global IDs."""

from dataclasses import dataclass

from app.customer_intelligence.schemas import Message


@dataclass(frozen=True, repr=False)
class Snapshot:
    message: Message
    context: dict
    history: dict[str, dict]
    entities: dict[str, str]
    owners: dict[str, str]
    quotes: dict[str, dict]
    prior: dict[str, dict]


def snapshot(
    message: Message, history: tuple[Message, ...], refs: dict, vehicles: list[dict]
) -> Snapshot:
    history = tuple(m for m in history[-8:] if m.key != message.key)
    sources = {
        f"h{i}": m.model_dump(include={"source_message_id", "source_part", "revision"})
        for i, m in enumerate(history, 1)
    }
    messages = {m.source_message_id: f"h{i}" for i, m in enumerate(history, 1)}

    def compact(m: Message) -> dict:
        data = {"by": m.speaker, "text": m.text}
        if m.reply_to:
            data["reply_to"] = messages.get(m.reply_to, "outside")
        return data

    context = {"new_evidence": compact(message)}
    if history:
        context["history"] = {h: compact(m) for h, m in zip(sources, history, strict=True)}
    owners = refs.get("vehicle_owners", {})
    quotes = refs.get("quotation_owners", {})
    prior = refs.get("prior_operations", {})
    entities = {}
    for prefix, keys in (
        ("o", refs.get("opportunity_ids", [])),
        ("v", owners),
        ("q", quotes),
        ("c", [str(v["id"]) for v in vehicles]),
    ):
        entities.update({f"{prefix}{i}": key for i, key in enumerate(keys, 1)})
    short = {key: h for h, key in entities.items()}
    if vehicles:
        context["catalog"] = {f"c{i}": [v["make"], v["model"]] for i, v in enumerate(vehicles, 1)}
    if owners:
        context["vehicles"] = {short[v]: short[o] for v, o in owners.items()}
    if quotes:
        context["quotes"] = {
            short[k]: [short[q["vehicle_id"] or q["opportunity_id"]], q["status"]]
            for k, q in quotes.items()
        }
    targets = {}
    counts = {"f": 0, "e": 0, "r": 0}
    named = {
        entry["fact"]["vehicle_id"]
        for entry in prior.values()
        if entry.get("fact", {}).get("field") == "model"
    }
    for key, op in prior.items():
        if key in named and op["operation"] == "create_vehicle":
            continue
        payload = op.get("fact") or op.get("event") or {}
        if payload or key not in short:
            prefix = "f" if "fact" in op else "e" if "event" in op else "r"
            counts[prefix] += 1
            handle = f"{prefix}{counts[prefix]}"
            entities[handle] = key
        else:
            handle = short[key]
        data = {k: v for k, v in payload.items() if not k.endswith(("_id", "_ids"))}
        if payload:
            data["type"] = "fact" if "fact" in op else "event"
            if data.get("field") == "model":
                data = {"type": "vehicle", "model": data["value"]}
        else:
            data = {
                "type": {
                    "create_opportunity": "opportunity",
                    "create_vehicle": "vehicle",
                    "clear_fact": "clear",
                    "resolve_event": "resolve",
                    "retract": "retract",
                }[op["operation"]],
                "q": op["evidence"],
            }
        scope = payload.get("vehicle_id") or payload.get("opportunity_id")
        if scope in short:
            data["on"] = short[scope]
        if payload.get("quotation_id") in short:
            data["quote"] = short[payload["quotation_id"]]
        if payload.get("catalog_vehicle_id") in short:
            data["cat"] = short[payload["catalog_vehicle_id"]]
        if "vehicle_ids" in payload:
            data["vehicles"] = [short[v] for v in payload["vehicle_ids"]]
        if op["source_message_id"] in messages:
            data["from"] = messages[op["source_message_id"]]
        data["by"] = op["subject"]
        data["mode"] = "inferred" if op["basis"] == "inferred" else op["modality"]
        targets[handle] = data
    if targets:
        context["prior"] = targets
    return Snapshot(message, context, sources, entities, owners, quotes, prior)
