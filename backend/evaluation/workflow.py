"""Synthetic inbox and media; real PostgreSQL, provider adapter, queue and send services."""

import json
import logging
from contextlib import contextmanager, nullcontext
from io import BytesIO
from time import perf_counter
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.ai_admin.models import AIAccountPolicy, AIPolicy, AIPrice
from app.ai_admin.service import Accounting
from app.assistance.models import AssistanceTrigger
from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.core.config import WhatsAppSettings
from app.customer_intelligence.contract import proposed_catalog_id
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.pipeline import analyze_message
from app.customer_intelligence.provider import DeepSeekExtractor
from app.customer_intelligence.schemas import Message as Source
from app.customer_intelligence.views import persisted_state
from app.reply_suggestions import automatic_queries, preparation, queries
from app.reply_suggestions.models import AutomaticSendActivity, ReplyPreparation
from app.reply_suggestions.service import suggest_reply
from app.resource_library.models import Resource, ResourceItem, VehicleModel
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.gowa_client import GoWAClient, send_message_id
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaStorage
from app.whatsapp.models import WhatsAppAccount
from evaluation.meter import Exchange
from evaluation.scenarios import APPROVED, GREETING, Case, Turn
from tests.integration.customer_intelligence.conftest import Inbox, inbox_factory

TARGET = "12025550123"
GO_WA_SLOT = "evaluation"


class Decisions(logging.Handler):
    """Only retain structured decision codes emitted by the production services."""

    def __init__(self, report: dict):
        super().__init__()
        self.events = report.setdefault("backend_decisions", [])

    def emit(self, record: logging.LogRecord) -> None:
        if record.msg in {"automatic_vehicle_photos_decision %s", "automatic_item_decision %s"}:
            self.events.append(json.loads(record.args[0]))
        elif record.msg.startswith(("automatic_reply ", "automatic_send ", "reply_preparation ")):
            fields = dict(part.split("=", 1) for part in record.getMessage().split() if "=" in part)
            self.events.append(
                {
                    k: v
                    for k, v in fields.items()
                    if k
                    in {
                        "decision",
                        "reason",
                        "outcome",
                        "attempt",
                        "error_type",
                        "source_message_id",
                    }
                }
            )


@contextmanager
def decisions(report: dict):
    handler = Decisions(report)
    logger = logging.getLogger("uvicorn.error.bi3li")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


@contextmanager
def timed(report: dict, name: str):
    started = perf_counter()
    try:
        yield
    finally:
        report["timings"].setdefault(name, []).append(perf_counter() - started)


def seed(
    box: Inbox, case: Case, storage: MediaStorage, images: dict, gowa_jid: str | None
) -> WhatsAppSettings:
    other = inbox_factory(box.sessions)()
    owner = box.user_id
    phone = str(box.conversation_id.int)
    with box.sessions.begin() as db:
        account = db.scalars(select(WhatsAppAccount).filter_by(user_id=owner)).one()
        account.phone_number_id, account.waba_id = phone, "123"
        if gowa_jid:
            account.provider, account.gowa_jid = "gowa", gowa_jid
            account.phone_number_id = f"gowa:{GO_WA_SLOT}-{phone}"
        contact = db.scalars(select(Contact).filter_by(user_id=owner)).one()
        contact.whatsapp_id = "12025550124" if case.fault == "wrong-target" else TARGET
        contact.phone_number = contact.whatsapp_id
        queries.set_preparation_enabled(db, owner, case.mode != "manual")
        if case.mode == "automatic":
            automatic_queries.set_enabled(db, owner, TARGET, gowa_account_id=account.id if gowa_jid else None)
        for index, name in enumerate((*case.catalog, "Private Master")):
            foreign = index == len(case.catalog)
            user = other.user_id if foreign else owner
            vehicle = case.key("foreign" if foreign else f"vehicle-{index}")
            make, model = name.split(" ", 1)
            db.add(VehicleModel(id=vehicle, user_id=user, make=make, model=model))
            db.flush()
            resource = case.key(f"gallery-{index}")
            db.add(
                Resource(
                    id=resource,
                    user_id=user,
                    vehicle_model_id=vehicle,
                    title=f"Photos {name}",
                    category="Photos",
                    archived=case.fault == "archived",
                )
            )
            db.flush()
            for position in range(3):
                item = case.key(f"photo-{index}-{position}")
                data = BytesIO()
                Image.new("RGB", (24, 24), (index * 40, position * 80, 100)).save(data, "PNG")
                images[str(item)] = data.getvalue()
                if case.fault != "missing":
                    storage.path(item).write_bytes(data.getvalue())
                db.add(
                    ResourceItem(
                        id=item,
                        user_id=user,
                        resource_id=resource,
                        kind="photo",
                        visibility="customer_facing",
                        position=position,
                        automatic_use=None if case.fault == "unapproved" else "vehicle_photo",
                        filename="photo.png",
                        mime_type="image/png",
                        size_bytes=data.tell(),
                    )
                )
        db.add(
            Resource(
                id=case.key("office"),
                user_id=owner,
                title="Adresse du showroom",
                category="Information",
                vehicle_model_id=case.key("vehicle-1") if case.fault == "citation" else None,
            )
        )
        db.flush()
        db.add(
            ResourceItem(
                id=case.key("address"),
                resource_id=case.key("office"),
                user_id=owner,
                kind="text",
                language="fr",
                text=GREETING if case.fault == "greeting" else APPROVED,
                visibility="customer_facing",
                position=0,
                automatic_use="greeting" if case.fault == "greeting" else "information",
            )
        )
    return WhatsAppSettings(
        _env_file=None,
        access_token=uuid4().hex,
        app_secret=uuid4().hex,
        verify_token=uuid4().hex,
        waba_id="123",
        phone_number_id=phone,
        authorized_recipient=TARGET,
        auto_send_test_recipient=TARGET,
        outbound_enabled=True,
        display_number="12025550125",
        api_version="v22.0",
    )


class Dispatch:
    def __init__(self, case: Case, report: dict):
        self.case, self.report = case, report
        self.images: dict[str, bytes] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        uploads, sends = self.report["uploads"], self.report["dispatch"]
        if request.url.path.endswith("/media"):
            (item,) = [key for key, data in self.images.items() if data in request.content]
            uploads.append(item)
            return httpx.Response(200, json={"id": str(len(uploads))})
        if not request.url.path.endswith("/messages"):
            raise RuntimeError("Unexpected simulated endpoint")
        payload = json.loads(request.content)
        entry = {
            "authorized": payload["to"] == TARGET,
            "kind": payload["type"],
            "result": "submitted",
        }
        if "image" in payload:
            entry["item"] = uploads[int(payload["image"]["id"]) - 1]
            entry["caption"] = payload["image"].get("caption")
        else:
            entry["text"] = payload["text"]["body"]
        sends.append(entry)
        if len(sends) == 2 and self.case.fault == "timeout":
            entry["result"] = "uncertain"
            raise httpx.ReadTimeout("simulated")
        if len(sends) == 2 and self.case.fault == "partial":
            entry["result"] = "failed"
            return httpx.Response(400, json={"error": {"code": 131000, "message": "simulated"}})
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{uuid4().hex}"}]})


class GoWADispatch(Dispatch):
    def __init__(self, case: Case, report: dict, jid: str, slot: str):
        super().__init__(case, report)
        self.jid, self.slot = jid, slot

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/devices/{self.slot}/status":
            result = {
                "device_id": self.slot, "jid": self.jid,
                "is_connected": True, "is_logged_in": True,
            }
        else:
            if request.method != "POST":
                raise ValueError("Unexpected mock request")
            if path == "/send/message":
                payload = json.loads(request.content)
                entry = {"authorized": payload["phone"] == TARGET, "kind": "text",
                         "text": payload["message"], "result": "submitted"}
            elif path == "/send/image":
                (item,) = [key for key, data in self.images.items() if data in request.content]
                self.report["uploads"].append(item)
                entry = {
                    "authorized": f'\r\n\r\n{TARGET}\r\n'.encode() in request.content,
                    "kind": "image", "item": item, "caption": None, "result": "submitted",
                }
            else:
                raise ValueError("Unexpected mock send request")
            self.report["dispatch"].append(entry)
            if len(self.report["dispatch"]) == 2 and self.case.fault == "timeout":
                entry["result"] = "uncertain"
                raise httpx.ReadTimeout("simulated")
            result = {"message_id": send_message_id(self.jid, UUID(request.headers["Idempotency-Key"]))}
        return httpx.Response(200, json={"code": "SUCCESS", "results": result})


def incoming(box: Inbox, turn: Turn, index: int, enqueue: bool):
    mid = box.stage(
        Source(
            source_message_id=str(index),
            speaker=getattr(turn, "speaker", "customer"),
            revision=1,
            source_part="voice_transcript" if turn.voice else "text",
            text=turn.text,
        )
    )
    with box.sessions.begin() as db:
        db.get(Conversation, box.conversation_id).read_version += 1
        if enqueue:
            queries.enqueue_preparation(db, box.user_id, box.conversation_id)
    return mid


def snapshot(box: Inbox, report: dict) -> None:
    store = box.reopen()
    state = store.state
    report["state"] = persisted_state(state)
    report["message_permission"] = state.permission("message")
    report["model_links"] = [
        str(proposed_catalog_id(item.operation))
        for item in state.history.values()
        if item.field == "model"
    ]
    with box.sessions.begin() as db:
        report["assistance_reasons"] = list(
            db.scalars(
                select(AssistanceTrigger.reason)
                .where(
                    AssistanceTrigger.user_id == box.user_id,
                    AssistanceTrigger.conversation_id == box.conversation_id,
                )
                .distinct()
                .order_by(AssistanceTrigger.reason)
            )
        )
        receipts = db.scalars(
            select(IntelligenceEntry)
            .filter_by(conversation_id=box.conversation_id)
            .order_by(IntelligenceEntry.position)
        )
        extracted = [
            call
            for call in report["calls"]
            if call["phase"] == "extraction" and call.get("raw_json") is not None
        ]
        report["reviews"] = []
        for index, r in enumerate(receipts):
            audit = r.reference_audit or {}
            call = extracted[index] if index < len(extracted) else None
            if call and "source_message_id" not in call["context"]["new_evidence"] and not audit:
                raise ValueError("Missing V3 receipt audit")
            if audit:
                original = audit.get("raw_json") or json.loads(audit["escaped_json"])
                if not call or original != call["raw_json"]:
                    raise ValueError("Stored extraction source mismatch")
                if report.get("variant") == "grouped" and (
                    audit.get("variant") != "grouped"
                    or (audit.get("origins") and len(audit["paths"]) != len(audit["origins"]))
                ):
                    raise ValueError("Missing grouped extraction audit")
            report["reviews"].append(
                {
                    "issues": r.issues,
                    "safe": r.automatic_review_safe,
                    "message_id": str(r.message_id),
                    "operation_count": r.operation_count,
                    "contract": audit.get("version", 2),
                    "origins": audit.get("origins"),
                    "normalizations": audit.get("changes", []),
                }
            )
        job = db.get(ReplyPreparation, (box.user_id, box.conversation_id))
        if job:
            report.update(status=job.status, attempts=job.attempts, suggestion=job.suggestion)
        activity = db.scalars(
            select(AutomaticSendActivity).filter_by(conversation_id=box.conversation_id)
        ).all()
        report["activities"] = [a.outcome for a in activity]
        report["enabled"] = db.get(User, box.user_id).auto_send_started_at is not None
        report["withdrawn"] = (
            db.scalars(select(Contact).filter_by(user_id=box.user_id)).one().auto_send_withdrawn_at
            is not None
        )
        report["outgoing"] = list(
            db.scalars(
                select(Message.status)
                .filter_by(conversation_id=box.conversation_id, direction="outbound")
                .where(Message.idempotency_key.is_not(None))
                .order_by(Message.created_at)
            )
        )
        # Keep an intentionally superseded job out of subsequent scenarios.
        if job and job.status == "queued":
            queries.set_preparation_enabled(db, box.user_id, False)


def exercise(
    sessions: sessionmaker,
    storage: MediaStorage,
    exchange: Exchange,
    headers: dict,
    report: dict,
    *,
    extractor: type[DeepSeekExtractor] = DeepSeekExtractor,
    whatsapp_provider: str = "meta",
) -> None:
    case = exchange.case
    box = inbox_factory(sessions)(conversation_id=case.key("conversation"))
    gowa = None
    gowa_jid = None
    accounting = None
    if whatsapp_provider == "gowa" and case.mode != "extraction":
        # Short slot/JID derived from this synthetic conversation. The full slot must
        # match the stored account; no deployed configuration is read.
        slot = f"{GO_WA_SLOT}-{box.conversation_id.int}"
        gowa_jid = f"{10**14 + box.conversation_id.int % 10**14}@s.whatsapp.net"
        gowa = GoWASettings(
            _env_file=None, enabled=True, outbound_enabled=True, automatic_enabled=True,
            devices={slot: {
                "api_key": uuid4().hex, "webhook_secret": uuid4().hex,
                "authorized_recipient": TARGET, "auto_send_test_recipient": TARGET,
            }},
        )
        with sessions.begin() as db:
            policy = db.get(AIPolicy, 1)
            policy.enabled = True
            # Separate the synthetic suite's aggregate budget from the per-case
            # owner limit. Only EvaluationTransport can book real paid calls.
            policy.daily_limit = policy.monthly_limit = 1_000_000_000
            db.add(AIAccountPolicy(
                owner_id=box.user_id, daily_limit=50_000_000, monthly_limit=50_000_000
            ))
            if db.get(AIPrice, 1) is None:
                db.add(AIPrice(id=1, model="deepseek-flash", cached_input=1,
                               uncached_input=100, output=100))
        accounting = Accounting(sessions)
        dispatch = GoWADispatch(case, report, gowa_jid, slot)
    else:
        dispatch = Dispatch(case, report)
    settings = (
        None if case.mode == "extraction" else seed(box, case, storage, dispatch.images, gowa_jid)
    )
    owner = {"user_id": box.user_id, "conversation_id": box.conversation_id}
    report["catalog"] = {str(case.key(f"vehicle-{i}")): name for i, name in enumerate(case.catalog)}

    def during_reply():
        if case.fault == "stale":
            report["interrupting_message"] = "Attendez, je change de modèle."
            incoming(box, Turn(report["interrupting_message"]), 99, True)
        if case.fault == "stop":
            with sessions.begin() as db:
                automatic_queries.set_enabled(db, box.user_id, None, emergency=True)

    exchange.on_reply = during_reply

    def observe(function, stage):
        def call(*args, **kwargs):
            with timed(report, stage):
                result = function(*args, **kwargs)
                if stage == "sending" and case.fault == "duplicate":
                    function(*args, **kwargs)
                return result

        return call

    with (
        decisions(report),
        httpx.Client(
            transport=httpx.MockTransport(exchange), headers=headers, trust_env=False
        ) as client,
        WhatsAppCloudClient(settings, transport=httpx.MockTransport(dispatch))
        if settings and gowa is None else nullcontext() as whatsapp,
        patch("app.whatsapp.automatic_target.GoWASettings", return_value=gowa)
        if gowa else nullcontext(),
        patch("app.conversations.service.GoWASettings", return_value=gowa)
        if gowa else nullcontext(),
        patch("app.conversations.service.GoWAClient", side_effect=lambda *args, **kwargs:
              GoWAClient(*args, **kwargs, transport=httpx.MockTransport(dispatch)))
        if gowa else nullcontext(),
        patch.object(preparation, "send_prepared", observe(preparation.send_prepared, "sending")),
        patch.object(preparation, "analyze_message", observe(analyze_message, "analysis")),
        patch.object(preparation, "suggest_reply", observe(suggest_reply, "suggestion")),
    ):
        version = 3
        if exchange.tape is not None:
            # Select from the recorded request, never by accepting alternate response shapes.
            version = next(
                (
                    2 if "source_message_id" in c["context"]["new_evidence"] else 3
                    for c in exchange.tape
                    if c["phase"] == "extraction"
                ),
                2,
            )
        provider = extractor(
            client, model="deepseek-flash", thinking="enabled", extraction_version=version,
            **({"accounting": accounting} if accounting else {}),
        )
        try:
            if case.mode == "extraction":
                for index, turn in enumerate(case.turns):
                    mid = incoming(box, turn, index, False)
                    preparation.analyze_message(box.reopen(), mid, provider)
                report["status"] = "extracted"
                return
            for index, turn in enumerate(case.turns):
                historic = case.history and index == 0
                mid = incoming(box, turn, index, case.mode != "manual" and not historic)
                if case.mode == "manual" or historic:
                    preparation.analyze_message(box.reopen(), mid, provider)
                if historic:
                    box.stage(
                        Source(
                            source_message_id="agent",
                            speaker="salesperson",
                            revision=1,
                            source_part="text",
                            text="D’accord.",
                        )
                    )
            if case.mode == "manual":
                suggestion = preparation.suggest_reply(
                    sessions, provider, storage, {}, **owner, message_id=mid
                )
                report.update(suggestion=suggestion.model_dump(mode="json"), status="suggested")
            else:
                attempts = 1 if exchange.live is not None else preparation.MAX_ATTEMPTS
                for attempt in range(1, attempts + 1):
                    exchange.attempt = attempt
                    with sessions.begin() as db:
                        job = db.get(ReplyPreparation, (box.user_id, box.conversation_id))
                        job.available_at = func.clock_timestamp()
                    with timed(report, "worker"):
                        worked = preparation.process_next_preparation(
                            sessions,
                            provider,
                            storage,
                            {},
                            auto_transcribe=True,
                            transport=(settings, whatsapp) if whatsapp is not None else None,
                        )
                    with sessions() as db:
                        job = db.get(ReplyPreparation, (box.user_id, box.conversation_id))
                        report.setdefault("worker_attempts", []).append(job.status)
                        if (
                            not worked
                            or job.status != "queued"
                            or case.fault == "stale"
                            or (
                                exchange.tape is not None
                                and len(exchange.calls) == len(exchange.tape)
                            )
                        ):
                            break
        finally:
            snapshot(box, report)
