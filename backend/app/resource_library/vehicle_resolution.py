"""Check catalog identity and literal citations without translating customer text."""

import re
from collections.abc import Iterator, Mapping
from uuid import UUID

from app.resource_library.schemas import CatalogVehicle


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def _spans(words: tuple[str, ...], label: tuple[str, ...]) -> Iterator[tuple[int, int]]:
    if label:
        for start in range(len(words) - len(label) + 1):
            if words[start:start + len(label)] == label:
                yield start, start + len(label)


def catalog_matches(text: str, catalog: Mapping[UUID, CatalogVehicle]) -> set[UUID]:
    """Recognize catalog labels or a quoted contiguous part of a model name."""
    words = _words(text)
    hits = []
    for vehicle in catalog.values():
        make, model, name = _words(vehicle.make), _words(vehicle.model), _words(vehicle.name)
        for label in (name, model, model[:1], make + model[:1]):
            hits.extend((start, end, vehicle.id) for start, end in _spans(words, label))
        if words and words != make and (
            next(_spans(model, words), None) is not None
            or next(_spans(name, words), None) is not None
        ):
            hits.append((0, len(words), vehicle.id))
    # Prefer a full make/model match over a model-only hit inside the same phrase.
    matches: set[UUID] = set()
    best = (-1, -1)
    for start, end, vehicle_id in sorted(hits, key=lambda hit: (hit[0], -hit[1])):
        if (start, end) == best or end > best[1]:
            matches.add(vehicle_id)
            best = (start, end)
    return matches


def reference_matches(
    vehicle_id: UUID,
    evidence: str | None,
    text: str,
    catalog: Mapping[UUID, CatalogVehicle],
    *,
    verified: frozenset[UUID] = frozenset(),
    quoted: frozenset[UUID] = frozenset(),
    excluded: frozenset[UUID] = frozenset(),
    allow_semantic: bool = False,
    allow_implicit: bool = False,
) -> bool:
    if vehicle_id not in catalog or (verified and verified != {vehicle_id}):
        return False
    if quoted and quoted != {vehicle_id}:
        return False
    if evidence is not None and evidence not in text:
        return False
    cited = catalog_matches(evidence, catalog) if evidence else set()
    if cited and cited != {vehicle_id}:
        return False
    if vehicle_id in excluded:
        return False
    latest = catalog_matches(text, catalog) - excluded
    if latest and latest != {vehicle_id}:
        return False
    return bool(
        cited or latest or verified or quoted
        or (allow_semantic if evidence is not None else allow_implicit)
    )
