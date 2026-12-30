"""Offline projection of controlled flat fixtures only. Never repair model output."""

import json


def grouped_sample(raw: str) -> str:
    doc = json.loads(raw)
    if "items" not in doc:  # Intentional malformed-envelope regression.
        return raw
    items = doc["items"]
    roots = []
    for item in items:
        owner = item.get("on", "")
        if owner.startswith("n"):
            parent = items[int(owner[1:]) - 1]
            parent.setdefault("items", []).append(item)
            del item["on"]
        else:
            roots.append(item)
        # The captured comparison pairs an existing vehicle with one new sibling.
        for i, member in enumerate(item.get("vehicles", [])):
            if member.startswith("n"):
                vehicle = items[int(member[1:]) - 1]
                roots.remove(vehicle)
                item["on"] = vehicle.pop("on")
                item["vehicles"][i] = vehicle
    return json.dumps({"v": 3, "items": roots}, ensure_ascii=False, separators=(",", ":"))
