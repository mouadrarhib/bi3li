"""Separate safeguard checks for unchanged recordings of the city regression."""

import json

from fastapi.testclient import TestClient

from app.customer_intelligence.fiche_schemas import ClientFiche


def recorded_city_checks(
    api: TestClient, path: str, fiche: ClientFiche, calls: list[dict]
) -> dict[str, bool]:
    city = next(field for field in fiche.profile if field.field == "city")
    history = {change.id: change for change in fiche.history}
    proposals = {history[key].fact.value: history[key] for key in city.conflicting_observation_ids}
    checks = {"three_proposals_preserved": set(proposals) == {"Tétouan", "Larache", "القصر الكبير"}}
    checks["manual_city_unchanged"] = city.locked and city.value == "Asilah"
    checks["summary_excludes_proposals"] = fiche.sales is not None and [
        field.value
        for field in fiche.profile
        if field.field == "city" and field.id in fiche.sales.summary.identity
    ] == ["Asilah"]
    for turn, call in enumerate(calls[1:4], 2):
        claim = json.loads(call["raw_json"])["items"][0]
        item = proposals.get(claim["value"])
        target = call["context"].get("prior", {}).get(claim.get("correct"), {}).get("value")
        checks[f"turn_{turn}_original_evidence_and_target"] = bool(
            item
            and item.evidence
            and item.evidence.excerpt == claim["q"]
            and (item.previous.value if item.previous else None) == target
            and bool(item.target_id) == bool(claim.get("correct"))
        )
    if not checks["three_proposals_preserved"]:
        return checks

    def decide(revision, action, value):
        return api.patch(
            f"{path}/fields/{city.id}",
            json={
                "action": action,
                "proposal_id": proposals[value].id,
                "expected_revision": revision,
            },
        )

    rejected = decide(fiche.revision, "reject_city", "Tétouan")
    stale = decide(fiche.revision, "accept_city", "القصر الكبير")
    accepted = decide(fiche.revision + 1, "accept_city", "القصر الكبير")
    current = ClientFiche.model_validate(api.get(path).json())
    field = next(item for item in current.profile if item.field == "city")
    decisions = {(change.action, change.target_id) for change in current.history}
    checks["reject_keeps_locked_city"] = (
        rejected.status_code == 200
        and rejected.json()["current"]["value"] == "Asilah"
        and proposals["Tétouan"].id not in rejected.json()["current"]["conflicting_observation_ids"]
    )
    checks["stale_acceptance_blocked"] = stale.status_code == 409
    checks["accepted_city_and_remaining_dispute_reloaded"] = (
        accepted.status_code == 200
        and field.locked
        and field.value == "القصر الكبير"
        and field.conflicting_observation_ids == [proposals["Larache"].id]
    )
    checks["decisions_link_to_original_proposals"] = {
        ("manual_accept_city", proposals["القصر الكبير"].id),
        ("manual_reject_city", proposals["Tétouan"].id),
    } <= decisions
    checks["original_proposal_evidence_unchanged"] = all(
        any(
            change.id == item.id
            and change.evidence == item.evidence
            and change.target_id == item.target_id
            for change in current.history
        )
        for item in proposals.values()
    )
    return checks
