"""Opt-in browser workflow with the real API, WebSocket, and isolated PostgreSQL."""

import json
import os
import re
import socket
import subprocess
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
import uvicorn
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from starlette.staticfiles import StaticFiles

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings
from app.commercial import worker
from app.commercial.refresh import refresh_batch
from app.contacts.models import Contact
from app.conversations.models import Conversation
from app.core.config import AuthSettings
from app.db.session import get_db, get_session_factory
from app.main import app
from app.notifications.models import CommercialNotification
from app.realtime import router as realtime
from app.reply_suggestions.router import automatic_transport_settings
from app.resource_library.models import VehicleModel
from app.transcription import notifications as db_notifications
from app.whatsapp.models import WhatsAppAccount
from tests.integration.test_commercial_actions import (
    api,
    document,
    fiche,
    label_api,
    publish,
    sales,
    set_field,
    task,
)
from tests.integration.test_customer_labels import assignment, create
from tests.unit.customer_intelligence.wire import CAR, NEW_QUOTE, PLAN, car, event, fact, plan

__all__ = ["api", "label_api"]
FRONTEND = Path(__file__).resolve().parents[3] / "frontend"
WRITES = {
    "POST": re.compile(
        r"/api/v1/(?:notifications/read-all|conversations/[0-9a-f-]+"
        r"/(?:read|assistance/resolve|fiche/sales))"
    ),
    "PATCH": re.compile(
        r"/api/v1/(?:notifications/[0-9a-f-]+|conversations/[0-9a-f-]+/fiche/fields/[^/]+)"
    ),
}


def create_fixture(api):
    with api.sessions.begin() as db:
        threads = db.scalars(
            select(Conversation).where(Conversation.user_id == api.owner.id).order_by(Conversation.id),
        ).all()
        first, second = threads[0].id, threads[1].id
        first_account, second_account = threads[0].whatsapp_account_id, threads[1].whatsapp_account_id
        db.get(WhatsAppAccount, first_account).display_name = "Agence Casablanca"
        db.get(WhatsAppAccount, second_account).display_name = "Agence Rabat"
        db.get(Contact, api.owner.contact).profile_name = "Cliente de vérification"
        clio, sandero = uuid4(), uuid4()
        db.add_all([
            VehicleModel(id=clio, user_id=api.owner.id, make="Renault", model="Clio"),
            VehicleModel(id=sandero, user_id=api.owner.id, make="Dacia", model="Sandero"),
        ])
    publish(
        api, first, "Une Clio au comptant, rappelez-moi.", plan(), car(), fact("model", "Clio", CAR),
        fact("payment_method", "cash", PLAN), event("call_requested"),
    )
    publish(
        api, second, "Un devis pour une Sandero.", plan(), car(), fact("model", "Sandero", CAR),
        event("quotation_request", {**CAR, **NEW_QUOTE}),
    )
    project = fiche(api, first)["opportunities"][0]["id"]
    second_project = fiche(api, second)["opportunities"][0]["id"]
    set_field(api, first, f"opportunity:{project}:sales_stage", action="set", value="qualified")
    set_field(api, second, f"opportunity:{second_project}:sales_stage", action="set", value="proposal")
    due = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    callback = sales(
        api, first, task("callback", "scheduled", title="Rappel de la Clio", due_at=due),
    )["id"]
    skipped = sales(
        api, first, task("follow_up", "scheduled", title="Relance déjà terminée", due_at=due),
    )["id"]
    record = sales(api, first, document("requested"))["id"]
    sales(api, first, document("received"), record)
    label = create(api, "Vérification")["id"]
    api.client.put(assignment(api.owner.contact, label), headers=api.owner.headers).raise_for_status()
    assert refresh_batch(api.sessions, owner=api.owner.id) == 2
    sales(api, first, task("follow_up", "completed", due_at=due), skipped)
    return {key: str(value) for key, value in {
        "first": first, "second": second, "account": first_account, "model": clio,
        "label": label, "project": project, "callback": callback, "document": record, "skipped": skipped,
    }.items()}


@contextmanager
def serve_browser(api):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        settings = AuthSettings(_env_file=None, csrf_trusted_origins=[origin])
        isolated_url = api.sessions.kw["bind"].url
        relay_url = isolated_url.set(host=isolated_url.query["host"])
        static = StaticFiles(directory=FRONTEND / "dist")

        def get_test_db():
            with api.sessions() as db:
                yield db

        @asynccontextmanager
        async def commercial_only(_app):
            async with (
                worker.commercial_projection_lifespan(),
                db_notifications.transcription_notifications_lifespan(
                    False, fiches=True, assistance=True, commercial_notifications=True,
                ),
            ):
                yield

        denied = []

        async def harness(scope, receive, send):
            path = scope.get("path", "")
            if scope["type"] == "http" and path.startswith("/api/"):
                method = scope["method"]
                if method != "GET" and (method not in WRITES or not WRITES[method].fullmatch(path)):
                    denied.append((method, path))
                    await JSONResponse({"detail": "Blocked by verification harness"}, 405)(
                        scope, receive, send,
                    )
                    return
            if scope["type"] != "http" or path.startswith("/api/"):
                await app(scope, receive, send)
            elif path.startswith("/assets/"):
                await static(scope, receive, send)
            else:
                await FileResponse(FRONTEND / "dist" / "index.html")(scope, receive, send)

        with (
            patch.dict(app.dependency_overrides, {
                get_db: get_test_db, get_session_factory: lambda: api.sessions,
                get_auth_settings: lambda: settings,
                automatic_transport_settings: lambda: None,
            }),
            patch.object(app.router, "lifespan_context", commercial_only),
            patch.object(worker, "get_session_factory", lambda: api.sessions),
            patch.object(realtime, "get_session_factory", lambda: api.sessions),
            patch.object(
                db_notifications, "DatabaseSettings",
                lambda: SimpleNamespace(url=relay_url),
            ),
        ):
            server = uvicorn.Server(uvicorn.Config(
                harness, log_level="warning", access_log=False, timeout_graceful_shutdown=3,
            ))
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = monotonic() + 10
                while thread.is_alive() and not server.started and monotonic() < deadline:
                    sleep(0.025)
                assert server.started
                yield origin, denied
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()


@pytest.mark.skipif(
    os.environ.get("BI3LI_COMMERCIAL_BROWSER") != "1",
    reason="requires an explicitly built frontend and Playwright Chromium",
)
def test_integrated_commercial_browser_workflow(api):
    assert (FRONTEND / "dist" / "index.html").is_file(), "Build the frontend before browser verification."
    fixture = create_fixture(api)
    with serve_browser(api) as (origin, denied):
        result = subprocess.run(
            ["node", "tests/browser/commercial-integrated.mjs"],
            cwd=FRONTEND, input=json.dumps({
                **fixture, "origin": origin, "cookieName": SESSION_COOKIE,
                "token": api.owner.headers["Cookie"].split("=", 1)[1],
            }), text=True, capture_output=True, timeout=90, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert not denied
    with api.sessions() as db:
        notices = db.scalars(select(CommercialNotification).where(
            CommercialNotification.user_id == api.owner.id,
            CommercialNotification.published_at.is_not(None),
        )).all()
        assert sorted(notice.kind for notice in notices) == [
            "assistance", "assistance", "callback_due", "document_verification",
        ]
        assert all(notice.record_id != fixture["skipped"] for notice in notices)
