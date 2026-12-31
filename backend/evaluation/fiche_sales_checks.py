"""Frozen sales-assistance checks against the same isolated fiche API."""

from fastapi.testclient import TestClient

from app.customer_intelligence.fiche_schemas import ClientFiche


def sales_checkpoint(
    api: TestClient, path: str, fixture: str, turn: int, fiche: ClientFiche
) -> dict[str, bool]:
    sales = fiche.sales
    if sales is None:
        return {"sales_projection": False}
    checks = {}
    kind = sales.recommendation.kind if sales.recommendation else None
    if fixture in {"fiche-conflict-dev", "fiche-conflict-holdout"}:
        city = next(field for field in fiche.profile if field.field == "city")
        if turn == 2:
            checks["disputed_city_not_summarized"] = city.id not in sales.summary.identity
        elif turn >= 3:
            checks["effective_manual_city_summarized"] = (
                city.locked
                and city.id in sales.summary.identity
                and city.intelligence is not None
                and city.value != city.intelligence.value
            )
    if fixture == "fiche-sales-cash-fresh":
        checks["cash_no_qualification_gap"] = not any(
            gap.field == "eligibility_support" for gap in sales.missing
        )
        if turn == 2:
            checks["open_quotation_recommendation"] = kind == "quotation"
    if fixture == "fiche-sales-financing-fresh":
        checks["financing_gap_follows_evidence"] = any(
            gap.field == "eligibility_support" for gap in sales.missing
        ) == (turn == 1)
    if fixture != "fiche-sales-workflow-dev":
        return checks
    checks.update(
        cash_no_qualification_gap=all(gap.field != "eligibility_support" for gap in sales.missing),
        unanswered_is_separate=len(sales.unanswered_event_ids) == 1
        and any(gap.field == "budget_max" and gap.status == "unknown" for gap in sales.missing),
        identity_and_project=bool(
            sales.summary.identity and sales.summary.projects and sales.summary.projects[0].vehicles
        ),
    )
    callback = {
        "kind": "task",
        "action": "callback",
        "title": "Rappel dossier",
        "status": "pending",
    }
    if turn == 1:
        checks["unknown_consent_blocks_callback"] = (
            sales.callback_permission is None
            and kind == "review_questions"
            and api.post(
                f"{path}/sales", json={"expected_revision": fiche.revision, "entry": callback}
            ).status_code
            == 422
        )
    elif turn == 2:
        checks["callback_requested"] = sales.callback_permission is True and kind == "callback"
    else:
        checks["withdrawn_callback_permission"] = (
            sales.callback_permission is False
            and kind != "callback"
            and api.post(
                f"{path}/sales", json={"expected_revision": fiche.revision, "entry": callback}
            ).status_code
            == 422
        )
    return checks


def schedule_callback(api: TestClient, path: str, fiche: ClientFiche) -> bool:
    response = api.post(
        f"{path}/sales",
        json={
            "expected_revision": fiche.revision,
            "entry": {
                "kind": "task",
                "action": "callback",
                "status": "scheduled",
                "title": "Rappel demandé",
                "due_at": "2031-01-23T10:00:00+01:00",
            },
        },
    )
    updated = ClientFiche.model_validate(api.get(path).json())
    return (
        response.status_code == 200
        and updated.revision == fiche.revision + 1
        and updated.sales is not None
        and updated.sales.recommendation is not None
        and updated.sales.recommendation.kind != "callback"
        and any(
            record.entry.status == "scheduled"
            and record.entry.kind == "task"
            and record.entry.action == "callback"
            for record in updated.sales.records
        )
    )


def sales_lifecycle(api: TestClient, path: str, fiche: ClientFiche) -> dict[str, bool]:
    """Exercise manual edits after extraction so frozen extraction revisions stay comparable."""
    checks = {}
    revision = fiche.revision
    endpoint = f"{path}/sales"

    def save(entry: dict, *, id: str | None = None, status: int = 200) -> str | None:
        nonlocal revision
        response = api.post(
            endpoint, json={"expected_revision": revision, "entry": entry, "id": id}
        )
        if response.status_code != status or (
            status == 200 and response.headers.get("cache-control") != "no-store"
        ):
            raise RuntimeError(
                f"Unexpected sales response {response.status_code} (expected {status})."
            )
        if status != 200:
            return None
        body = response.json()
        if body["revision"] != revision + 1:
            raise RuntimeError("Missing workflow ledger revision.")
        revision = body["revision"]
        return body["id"]

    callback = next(
        (
            record
            for record in fiche.sales.records
            if record.entry.kind == "task" and record.entry.action == "callback"
        ),
        None,
    )
    if callback:
        saved_callback = callback.entry.model_dump(mode="json")
        save({**saved_callback, "notes": "Replanification"}, id=str(callback.id), status=422)
        save({**saved_callback, "status": "cancelled"}, id=str(callback.id))
    task = {
        "kind": "task",
        "action": "await_information",
        "title": "Budget maximal demandé",
        "status": "pending",
        "notes": "Confirmation attendue",
        "opportunity_id": fiche.opportunities[0].id,
    }
    task_id = save(task)
    save({**task, "status": "scheduled"}, id=task_id, status=422)
    planned = {**task, "status": "scheduled", "due_at": "2031-01-23T10:00:00+01:00"}
    save(planned, id=task_id)
    save({**planned, "status": "completed"}, id=task_id)
    save({**task, "status": "pending"}, id=task_id, status=422)
    other = {**task, "action": "follow_up", "title": "Relecture du dossier"}
    other_id = save(other)
    save({**other, "status": "cancelled"}, id=other_id)

    document = {"kind": "document", "status": "requested", "title": "Pièce consultée en concession"}
    document_id = save(document)
    save({**document, "status": "verified"}, id=document_id, status=422)
    stale = api.post(
        endpoint,
        json={
            "expected_revision": revision - 1,
            "id": document_id,
            "entry": {**document, "status": "received"},
        },
    )
    checks["stale_workflow_rejected"] = stale.status_code == 409
    save({**document, "status": "received"}, id=document_id)
    received = ClientFiche.model_validate(api.get(path).json()).sales
    checks["received_requires_manual_verification"] = received is not None and any(
        str(record.id) == document_id and record.entry.status == "received"
        for record in received.records
    )
    save({**document, "status": "verified", "notes": "Original contrôlé"}, id=document_id)

    reloaded = ClientFiche.model_validate(api.get(path).json())
    if reloaded.sales is None:
        return {**checks, "reloaded_sales_projection": False}
    records = {str(record.id): record for record in reloaded.sales.records}
    if callback:
        checks["callback_cancellable_after_refusal"] = [
            item.entry.status for item in records[str(callback.id)].history
        ] == ["scheduled", "cancelled"]
    checks["completed_action_history_reloaded"] = (
        [item.entry.status for item in records[task_id].history]
        == ["pending", "scheduled", "completed"]
        and records[task_id].entry.due_at is not None
        and records[task_id].entry.notes == "Confirmation attendue"
    )
    checks["cancelled_action_history_reloaded"] = [
        item.entry.status for item in records[other_id].history
    ] == [
        "pending",
        "cancelled",
    ]
    checks["document_history_reloaded"] = [
        item.entry.status for item in records[document_id].history
    ] == ["requested", "received", "verified"] and records[
        document_id
    ].entry.notes == "Original contrôlé"
    checks["workflow_keeps_intelligence"] = (
        reloaded.revision == revision
        and reloaded.history == fiche.history
        and reloaded.sales.summary == fiche.sales.summary
    )
    return checks
