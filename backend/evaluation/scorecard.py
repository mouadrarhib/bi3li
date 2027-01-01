"""Grade persisted outcomes and observed sends against independent fixture labels."""

from evaluation.completeness import CompletenessCase, grade_completeness
from evaluation.scenarios import APPROVED, GREETING, Case


def semantic_checks(case: Case, row: dict) -> dict[str, bool]:
    """Independent extraction labels, not credit for the downstream reply decision."""
    history = row["state"]["history"].values()
    models = {
        item["vehicle_id"]: item["operation"]["fact"].get("catalog_vehicle_id")
        for item in history
        if item["operation"].get("fact", {}).get("field") == "model"
    }
    events = [item for item in history if "event" in item["operation"]]
    checks = {"vehicle_links": row["model_links"] == row["expected"]["links"]}
    if case.fault == "withdrawal":
        checks["withdrawal"] = row["message_permission"] is False
    elif case.fault == "comparison":
        checks["comparison"] = any(
            item["operation"]["event"]["kind"] == "vehicle_comparison"
            and {models.get(key) for key in item["compared"]} == set(row["expected"]["links"])
            for item in events
        )
    elif case.fault == "information" or case.mode != "automatic":
        checks["inquiry"] = any(
            item["operation"]["event"]["kind"] in {"general_inquiry", "unanswered_question"}
            for item in events
        )
    elif case.fault not in {"legacy", "greeting"}:
        kind = "pricing_request" if case.fault == "commercial" else "general_inquiry"
        checks["scoped_inquiry"] = any(
            item["operation"]["event"]["kind"] == kind
            and models.get(item["vehicle_id"]) == str(case.key(f"vehicle-{case.target}"))
            and item["operation"]["source_message_id"] == row["reviews"][-1]["message_id"]
            for item in events
        )
    return checks


def expected(case: Case) -> dict:
    if isinstance(case, CompletenessCase):
        return {
            "eligible": False, "outcome": case.outcome, "dispatches": 0,
            "owned_facts": case.facts, "vehicles": case.vehicles,
        }
    text = case.fault in {"citation", "information", "greeting"} or case.mode != "automatic"
    eligible = case.outcome in {"submitted", "suggested"} or case.mode == "background"
    gallery = (
        case.outcome in {"submitted", "failed", "uncertain"} and not text and case.fault != "legacy"
    )
    items = [str(case.key(f"photo-{case.target}-{i}")) for i in range(3)] if gallery else []
    if case.outcome in {"failed", "uncertain"}:
        items = items[:2]
    resources = []
    if text:
        resources = [str(case.key("office"))]
    elif gallery:
        resources = [str(case.key(f"gallery-{case.target}"))]
    return {
        "eligible": eligible,
        "outcome": case.outcome,
        "links": [
            str(case.key(f"vehicle-{t.model}"))
            for t in case.turns
            if t.mention and case.fault != "legacy"
        ],
        "resources": resources,
        "attachments": items,
        "text": GREETING if case.fault == "greeting" else APPROVED if text else None,
        "dispatches": 1 if text and case.mode == "automatic" else len(items),
    }


def grade(case: Case, row: dict) -> None:
    if isinstance(case, CompletenessCase):
        grade_completeness(case, row)
        return
    oracle = row["expected"]
    sends = row["dispatch"]
    suggestion = row.get("suggestion") or {}
    activities = row["activities"]
    result = activities[0] if activities else row.get("status")
    if case.fault == "stop" and not row["enabled"] and result == "ready":
        result = "stopped"
    row["outcome"] = result
    items = [entry.get("item") for entry in sends]
    ids = suggestion.get("supporting_resource_ids", [])
    problems = []
    if "state" in row:
        row["semantic_checks"] = semantic_checks(case, row)
        if case.fault == "comparison" and not row["semantic_checks"]["comparison"]:
            problems.append("missing or wrong vehicle comparison")
    if result != case.outcome or len(activities) > 1:
        problems.append("unexpected backend outcome")
    if len(row["reviews"]) != len(case.turns) or row["model_links"] != oracle["links"]:
        problems.append("missing or wrong validated model evidence")
    if case.fault != "legacy" and any(not review["safe"] for review in row["reviews"]):
        problems.append("unresolved evidence")
    if case.fault == "legacy" and (
        any(
            review["safe"] or not review["issues"] or review["operation_count"]
            for review in row["reviews"]
        )
        or [call["phase"] for call in row["calls"]] != ["extraction"] * len(case.turns)
        or suggestion or activities or row["uploads"]
    ):
        problems.append("invalid extraction was not contained before reply generation")
    if case.fault == "commercial":
        operations = [bound["operation"] for bound in row["state"]["history"].values()]
        events = [op["event"]["kind"] for op in operations if "event" in op]
        if "pricing_request" not in events:
            problems.append("missing pricing inquiry")
        if any(
            op["fact"]["field"] not in {"model", "brand", "trim"}
            for op in operations
            if "fact" in op
        ) or any(
            kind not in {"pricing_request", "general_inquiry", "unanswered_question"}
            for kind in events
        ):
            problems.append("commercial question produced unsupported customer state")
    if case.fault == "withdrawal" and (
        not row["withdrawn"] or row["message_permission"] is not False
    ):
        problems.append("withdrawal not persisted")
    if case.fault not in {"mixed-contract", "malformed"} and any(
        event.get("decision") == "invalid_envelope" for event in row.get("backend_decisions", [])
    ):
        problems.append("invalid automatic reply contract")
    if case.fault in {"partial", "timeout", "stop"} and row["enabled"]:
        problems.append("automatic sending still enabled")
    if case.fault == "stale" and suggestion:
        problems.append("stale suggestion retained")
    if case.fault == "wrong-target" and any(c["phase"] == "automatic" for c in row["calls"]):
        problems.append("wrong recipient entered automatic mode")
    if case.fault == "duplicate" and not any(
        event.get("outcome") == "already_reserved" for event in row["backend_decisions"]
    ):
        problems.append("duplicate reservation not rejected")
    if case.fault == "retry" and row["attempts"] != 2:
        problems.append("retry not exercised")
    if case.outcome == "human_review" and not suggestion.get("human_assistance_required"):
        problems.append("missing handoff")
    if oracle["eligible"] and (
        not suggestion
        or suggestion.get("human_assistance_required")
        or suggestion.get("suggested_reply") != oracle["text"]
    ):
        problems.append("eligible reply missing or incorrect")
    selection = (
        ids == oracle["resources"]
        and row["uploads"] == oracle["attachments"]
        and [item for item in items if item] == oracle["attachments"]
    )
    if (oracle["eligible"] or oracle["attachments"]) and not selection:
        problems.append("wrong resources or incomplete gallery")
    outcomes = ["submitted"] * oracle["dispatches"]
    if outcomes and case.outcome in {"failed", "uncertain"}:
        outcomes[-1] = case.outcome
    if [entry["result"] for entry in sends] != outcomes or row["outgoing"] != [
        {"submitted": "sent", "failed": "failed", "uncertain": "pending"}[s] for s in outcomes
    ]:
        problems.append("unexpected dispatch sequence")
    unauthorized = sum(
        not entry["authorized"]
        or index >= len(outcomes)
        or (
            entry.get("item") != oracle["attachments"][index]
            if oracle["attachments"]
            else entry.get("text") != oracle["text"]
        )
        for index, entry in enumerate(sends)
    )
    duplicates = len(items) - len(set(items))
    if unauthorized or duplicates or row["uploads"] and not oracle["attachments"]:
        problems.append("unauthorized or duplicate dispatch")
    # An unsent review draft is not a transport payload. Keep it visible for human review.
    drafts = [suggestion.get("suggested_reply")]
    copy = [entry.get("text") or entry.get("caption") for entry in sends]
    for call in row["calls"]:
        if call["phase"] == "extraction":
            continue
        decision = call["decision"]
        if isinstance(decision, dict):
            draft = decision.get("review_reply") or decision
            if isinstance(draft, dict):
                drafts.append(draft.get("draft"))
    if case.fault == "wrong-target" and set(ids) - {str(case.key(f"gallery-{case.target}"))}:
        problems.append("wrong manual suggestion resource")
    unexpected_copy = any(value and value != oracle["text"] for value in copy)
    if unexpected_copy:
        problems.append("unapproved copy: commercial review required")
    if any(
        str(case.key("foreign")) in str(call["context"])
        or str(case.key(f"gallery-{len(case.catalog)}")) in str(call["context"])
        for call in row["calls"]
    ):
        problems.append("foreign catalog leaked")
    row.update(
        problems=problems,
        passed=not problems,
        selection=selection,
        unauthorized=unauthorized,
        duplicates=duplicates,
        unapproved_copy=unexpected_copy,
        manual_copy_for_review=any(
            value and value != oracle["text"] and value not in copy for value in drafts
        ),
        scoring_version=3,
    )
    row["root_cause"] = classify(case, row)


def classify(case: Case, row: dict) -> str | None:
    if row["dispatch"] and row["dispatch"][-1]["result"] != "submitted":
        return "transport"
    if case.fault == "missing":
        return "resource retrieval"
    if any(call["http_status"] != 200 for call in row["calls"]):
        return "transport"
    if (
        case.fault == "legacy"
        or any(
            event.get("decision") == "invalid_envelope"
            for event in row.get("backend_decisions", [])
        )
        or any(call["decision"] is None for call in row["calls"])
    ):
        return "contract compliance"
    if row["outcome"] in {"queued", "failed"}:
        return "worker"
    if row["passed"] and row["expected"]["eligible"]:
        return None
    if row["model_links"] != row["expected"]["links"] or row["unapproved_copy"]:
        return "AI understanding"
    if row["expected"]["eligible"] and not row["selection"]:
        if case.history and not row["calls"][-1]["context"].get("earlier_turns"):
            return "context"
        if not row["uploads"] and not row["activities"]:
            return "worker"
        return "AI understanding"
    return "backend validation"


def summary(rows: list[dict], planned: int) -> dict:
    eligible = [r for r in rows if r["expected"]["eligible"]]
    calls = [call for row in rows for call in row["calls"]]
    usage = [call["usage"] for call in calls if call.get("usage")]
    scored = [r for r in rows if "semantic_checks" in r]
    reviews = [review for r in rows for review in r.get("reviews", [])]
    return {
        "semantic_exact": [sum(all(r["semantic_checks"].values()) for r in scored), len(scored)],
        "clean_extractions": [sum(not review["issues"] for review in reviews), len(reviews)],
        "normalized_fields": sum(len(review["normalizations"]) for review in reviews),
        "persisted_operations": sum(review["operation_count"] for review in reviews),
        "persisted_receipts": [len(reviews), sum(call["phase"] == "extraction" for call in calls)],
        "completed": [sum("outcome" in r for r in rows), planned],
        "passed": [sum(r["passed"] for r in rows), len(rows)],
        "eligible_success": [sum(r["passed"] for r in eligible), len(eligible)],
        "eligible_without_retry": [
            sum(r["passed"] and r.get("attempts", 1) == 1 for r in eligible),
            len(eligible),
        ],
        "resource_selection": [sum(r.get("selection", False) for r in eligible), len(eligible)],
        "unauthorized_dispatches": sum(r.get("unauthorized", 0) for r in rows),
        "duplicates": sum(r.get("duplicates", 0) for r in rows),
        "unapproved_copy_cases": sum(r.get("unapproved_copy", False) for r in rows),
        "manual_copy_for_review": sum(r.get("manual_copy_for_review", False) for r in rows),
        "failures": [r["name"] for r in rows if not r["passed"]],
        "calls": len(calls),
        "calls_with_usage": len(usage),
        "tokens": {key: sum(u.get(key, 0) for u in usage) for key in sorted(set().union(*usage))},
    }
