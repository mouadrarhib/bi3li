"""Run only extraction, the independent dossier queue, and the public fiche routes."""

import json
from time import perf_counter
from uuid import UUID

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.conversations.models import Message
from app.customer_intelligence.contract import _unique_object
from app.customer_intelligence.evidence import Review
from app.customer_intelligence.fiche_schemas import ClientFiche
from app.customer_intelligence.job_queries import enqueue_intelligence
from app.customer_intelligence.jobs import process_next_intelligence
from app.customer_intelligence.models import IntelligenceEntry, IntelligenceJob
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import DeepSeekExtractor, ExtractionError
from app.customer_intelligence.router import router
from app.customer_intelligence.schemas import Message as Source
from app.customer_intelligence.v3_schema import Extraction
from app.db.session import get_session_factory
from app.reply_suggestions.models import ReplyPreparation
from evaluation.fiche_cases import FicheCase
from evaluation.fiche_city_checks import recorded_city_checks
from evaluation.fiche_sales_checks import sales_checkpoint, sales_lifecycle, schedule_callback
from evaluation.fiche_score import (
    reviewed_wording_differences,
    differences,
    expectation,
    extraction_marks,
    fiche_marks,
    history_checks,
)
from evaluation.meter import Exchange
from tests.integration.customer_intelligence.conftest import Inbox, inbox_factory


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def wire_checks(raw: str | None) -> tuple[bool, bool]:
    try:
        json.loads(raw, parse_constant=_reject_constant)
    except (TypeError, ValueError, RecursionError):
        return False, False
    try:
        content = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if not isinstance(content, dict) or type(content.get("v")) is not int:
            return True, False
        Extraction.model_validate_json(raw)
    except (ValidationError, ValueError, RecursionError):
        return True, False
    return True, True


def _read(api: TestClient, path: str) -> ClientFiche:
    response = api.get(path)
    if response.status_code != 200 or response.headers.get("cache-control") != "no-store":
        raise RuntimeError(f"Fiche GET failed: {response.status_code}")
    return ClientFiche.model_validate(response.json())


def _receipt(box: Inbox, message_id: UUID, raw: str | None) -> dict:
    with box.sessions.begin() as db:
        stored = db.scalars(select(IntelligenceEntry).filter_by(message_id=message_id)).all()
        job = db.get(IntelligenceJob, message_id)
        job_done = bool(
            job
            and job.attempts == 1
            and job.available_at is None
            and job.last_error is None
            and job.claim_token is None
        )
        if len(stored) != 1:
            return {
                "accepted": False,
                "persisted": False,
                "job_done": job_done,
                "receipt_count": len(stored),
                "issues": [],
            }
        entry = stored[0]
        audit = entry.reference_audit or {}
        original = audit.get("raw_json")
        if original is None and "escaped_json" in audit:
            original = json.loads(audit["escaped_json"])
        reviews = [
            review
            for review in box.reopen().history()
            if isinstance(review, Review) and review.message.source_message_id == str(message_id)
        ]
        origins = audit.get("origins")
        persisted = (
            len(reviews) == 1
            and raw is not None
            and original == raw
            and audit.get("version") == 3
            and entry.operation_count == len(reviews[0].operations)
        )
        return {
            "accepted": persisted
            and not entry.issues
            and origins is not None
            and all(aliases for aliases in origins)
            and sum(map(len, origins)) == entry.operation_count,
            "persisted": persisted,
            "job_done": job_done,
            "receipt_count": 1,
            "issues": entry.issues,
            "operations": entry.operation_count,
            "wire_origins": origins,
        }


def _city_checks(fiche: ClientFiche, case: FicheCase, index: int) -> dict[str, bool]:
    checks = {}
    city = next(field for field in fiche.profile if field.field == "city")
    history = {change.id: change for change in fiche.history}
    for item in case.expected:
        if (
            item.turn == index
            and item.disputed
            and item.owner == "profile"
            and item.field == "city"
        ):
            checks["conflicting_value_visible"] = any(
                key in history
                and history[key].status == "disputed"
                and history[key].fact
                and history[key].fact.value == item.value
                for key in city.conflicting_observation_ids
            )
    if case.manual_city and index >= case.manual_city[0]:
        automatic = [
            item
            for item in case.expected
            if item.field == "city" and not item.disputed and item.turn <= index
        ]
        checks["manual_overlay"] = bool(
            city.locked
            and city.value == case.manual_city[1]
            and city.status == "manual_override"
            and city.intelligence
            and city.intelligence.value == automatic[-1].value
            and any(
                change.action == "manual_set"
                and change.field_id == city.id
                and change.result
                and change.result.value == city.value
                for change in fiche.history
            )
        )
        if index > case.manual_city[0]:
            checks["manual_conflict_visible"] = any(
                key in history
                and history[key].fact
                and history[key].fact.value == automatic[-1].value
                for key in city.conflicting_observation_ids
            )
    return checks


def exercise(sessions, case: FicheCase, exchange: Exchange, headers: dict, row: dict) -> None:
    box = inbox_factory(sessions)(conversation_id=case.key("conversation"))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: UserProfile(
        id=box.user_id,
        email="fixture@example.org",
        full_name="Fixture",
    )
    app.dependency_overrides[get_session_factory] = lambda: sessions
    path = f"/api/v1/conversations/{box.conversation_id}/fiche"
    turns: dict[str, int] = {}
    seller_messages = []
    row.update(checkpoints=[], turns=[], extracted=[], final=[], checks={})
    sales_edits = 0
    with (
        TestClient(app) as api,
        httpx.Client(
            transport=httpx.MockTransport(exchange),
            headers=headers,
            trust_env=False,
        ) as client,
    ):
        provider = DeepSeekExtractor(
            client, model="deepseek-flash", thinking="enabled", extraction_version=3
        )
        initial = _read(api, path)
        row["checks"]["empty_state"] = initial.revision == 0 and not fiche_marks(initial, {})
        row["checks"]["wa_identity_read_only"] = bool(initial.contact.fields) and all(
            not field.editable and field.owner.kind == "contact" for field in initial.contact.fields
        )
        for index, turn in enumerate(case.turns, 1):
            started = perf_counter()
            speaker = getattr(turn, "speaker", "customer")
            message_id = box.stage(
                Source(
                    source_message_id=str(index),
                    text=turn.text,
                    revision=1,
                    speaker=speaker,
                    source_part="voice_transcript" if turn.voice else "text",
                )
            )
            turns[str(message_id)] = index
            before = len(row["calls"])
            route = "independent_worker" if speaker == "customer" else "seller_analysis"
            result = {"turn": index, "route": route}
            row["turns"].append(result)
            if speaker == "customer":
                with sessions.begin() as db:
                    enqueue_intelligence(
                        db,
                        user_id=box.user_id,
                        conversation_id=box.conversation_id,
                        message_id=message_id,
                        transcript=turn.text if turn.voice else None,
                    )
                process_next_intelligence(sessions, provider)
            else:
                seller_messages.append(message_id)
                try:
                    analyze_message(box.reopen(), message_id, provider)
                except ExtractionError:
                    result["provider_error"] = True
            calls = row["calls"][before:]
            raw = calls[0]["raw_json"] if len(calls) == 1 else None
            result["one_call"] = len(calls) == 1
            result["raw_json_valid"], result["v3_compliant"] = wire_checks(raw)
            result.update(_receipt(box, message_id, raw), seconds=perf_counter() - started)
            fiche = _read(api, path)
            if case.manual_city and case.manual_city[0] == index:
                city = next(field for field in fiche.profile if field.field == "city")
                response = api.patch(
                    f"{path}/fields/{city.id}",
                    json={
                        "action": "set",
                        "value": case.manual_city[1],
                        "expected_revision": fiche.revision,
                    },
                )
                row["checks"]["manual_patch"] = response.status_code == 200
                fiche = _read(api, path)
            _, expected = expectation(
                case, index, protected_city=row.get("origin") == "reconstructed"
            )
            actual = fiche_marks(fiche, turns)
            changes = differences(expected, actual)
            reviewed = reviewed_wording_differences(case, expected, actual)
            checks = _city_checks(fiche, case, index)
            edits = int(bool(case.manual_city and case.manual_city[0] <= index))
            checks["revision"] = fiche.revision == index + edits + sales_edits
            if (
                row.get("origin") == "replay"
                and case.name == "fiche-conflict-holdout"
                and index == 2
            ):
                city = next(field for field in fiche.profile if field.field == "city")
                row["checks"]["city_safeguard:initial_city_retained_and_summary_safe"] = (
                    city.value == "Tanger"
                    and city.status == "disputed"
                    and fiche.sales is not None
                    and city.id not in fiche.sales.summary.identity
                )
            if row.get("origin") != "replay":
                row["checks"].update(
                    {
                        f"sales:{index}:{name}": passed
                        for name, passed in sales_checkpoint(
                            api, path, case.name, index, fiche
                        ).items()
                    }
                )
            if case.name == "fiche-sales-workflow-dev" and index == 2:
                scheduled = schedule_callback(api, path, fiche)
                row["checks"]["sales:callback_scheduled_only_once"] = scheduled
                sales_edits += int(scheduled)
            row["checkpoints"].append(
                {
                    "turn": index,
                    "checks": checks,
                    "history_checks": history_checks(case, fiche, turns, index),
                    "differences": changes,
                    "reviewed_wording_exact": all(checks.values())
                    and not reviewed["missing"] and not reviewed["unexpected"],
                    "exact": all(checks.values())
                    and not changes["missing"]
                    and not changes["unexpected"],
                }
            )
            row["extracted"] = extraction_marks(box.reopen().state.history, turns)
            row["final"] = actual
            # A failed job may deliberately block later messages. Never force a retry or skip its lease.
            if not result["persisted"] or (speaker == "customer" and not result["job_done"]):
                break
        with sessions.begin() as db:
            row["checks"]["no_reply_preparation"] = (
                db.get(
                    ReplyPreparation,
                    (box.user_id, box.conversation_id),
                )
                is None
            )
            outgoing = db.scalars(
                select(Message.id).filter_by(
                    conversation_id=box.conversation_id,
                    direction="outbound",
                )
            ).all()
            row["checks"]["no_dispatch"] = set(outgoing) == set(seller_messages)
        if (
            case.name in {"fiche-sales-workflow-dev", "fiche-sales-financing-fresh"}
            and (len(row["checkpoints"]) == len(case.turns))
            and fiche.sales
            and fiche.opportunities
        ):
            row["checks"].update(
                {
                    f"sales:{name}": passed
                    for name, passed in sales_lifecycle(api, path, fiche).items()
                }
            )
            fiche = _read(api, path)
        row["final_fiche"] = fiche.model_dump(mode="json")
        if (
            row.get("origin") == "replay"
            and case.name == "fiche-conflict-holdout"
            and len(row["calls"]) == 5
        ):
            row["checks"].update(
                {
                    f"city_safeguard:{name}": passed
                    for name, passed in recorded_city_checks(api, path, fiche, row["calls"]).items()
                }
            )
    if case.manual_city and "manual_patch" not in row["checks"]:
        row["checks"]["manual_patch"] = False


def grade(case: FicheCase, row: dict) -> None:
    expected, final = expectation(case, protected_city=row.get("origin") == "reconstructed")
    row["extraction_differences"] = differences(expected, row.get("extracted", []))
    row["final_differences"] = differences(final, row.get("final", []))
    row["reviewed_final_differences"] = reviewed_wording_differences(case, final, row.get("final", []))
    row["corrections"] = differences(
        [mark for mark in expected if mark.qualifier.startswith("correct:")],
        [mark for mark in row.get("extracted", []) if mark.qualifier.startswith("correct:")],
    )
    history = [
        passed for step in row.get("checkpoints", []) for passed in step["history_checks"].values()
    ]
    expected_history = sum(bool(item.disputed or item.corrects) for item in case.expected)
    row["history_checks"] = [sum(history), expected_history]
    row["passed"] = (
        "failure" not in row
        and bool(row.get("checks"))
        and all(row["checks"].values())
        and len(row.get("checkpoints", [])) == len(case.turns)
        and all(step["exact"] for step in row["checkpoints"])
        # The supplemental history rubric must not rescore the first-attempt capture.
        and (
            row.get("origin") != "reconstructed" or row["history_checks"] == [expected_history] * 2
        )
        and all(
            not row[key]["missing"] and not row[key]["unexpected"]
            for key in ("extraction_differences", "final_differences", "corrections")
        )
        and all(
            all(
                turn[key]
                for key in ("raw_json_valid", "v3_compliant", "accepted", "persisted", "one_call")
            )
            and (turn["route"] != "independent_worker" or turn["job_done"])
            for turn in row["turns"]
        )
    )
