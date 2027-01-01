"""Exercise owner sessions, binding and provider management without network access."""

from base64 import b64decode
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings
from app.auth.models import User, UserSession
from app.auth.security import generate_session_token, hash_session_token
from app.core.config import AuthSettings
from app.db.session import get_db
from app.main import app
from app.whatsapp.gowa_client import GoWAClient
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.gowa_connection_router import management_settings
from app.whatsapp.gowa_queries import gowa_account
from app.whatsapp.gowa_service import associate_gowa
from app.whatsapp.models import WhatsAppAccount
from app.whatsapp.service import WhatsAppAssociationError

ROOT = "/api/v1/whatsapp/gowa/connections"
ORIGIN = "https://bi3li.test"
PHONE = "12025550101"
JID = f"{PHONE}@s.whatsapp.net"
QR_PATH = "/statics/qrcode/scan-qr-184b7cee-d154-47ba-b664-bbb36947baa7.png"
PNG = b"\x89PNG\r\n\x1a\nfixture"


class Provider:
    jid = ""
    connected = False
    logged_in = False
    login_failure = False

    def __init__(self):
        self.requests = []

    def handle(self, request: httpx.Request):
        path = request.url.path
        assert request.url.host == "gowa.test"
        assert request.headers["Authorization"] == "Bearer " + "a" * 32
        self.requests.append((request.method, path))
        if path.endswith("/status"):
            result = {
                "device_id": "test-slot",
                "jid": self.jid,
                "is_connected": self.connected,
                "is_logged_in": self.logged_in,
            }
        elif path.endswith("/login"):
            assert not self.jid
            if self.login_failure:
                return httpx.Response(502)
            result = {
                "device_id": "test-slot",
                "qr_link": f"https://gowa.test{QR_PATH}?sig=private",
                "qr_duration": 30,
            }
        elif path == QR_PATH:
            assert request.url.params["sig"] == "private"
            return httpx.Response(200, content=PNG, headers={"Content-Type": "image/png"})
        elif path.endswith("/reconnect"):
            assert self.jid == JID and not self.connected
            self.connected = True
            result = None
        elif path.endswith("/logout"):
            assert self.jid == JID
            self.jid, self.connected, self.logged_in = "", False, False
            result = None
        else:
            pytest.fail(f"Unexpected mock GoWA request: {request.method} {path}")
        return httpx.Response(200, json={"code": "SUCCESS", "results": result})

    def paired(self, jid=JID):
        self.jid, self.connected, self.logged_in = jid, True, True


@pytest.fixture
def sessions(postgres_at):
    with postgres_at() as (engine, _):
        yield sessionmaker(bind=engine)


@pytest.fixture
def lab(sessions, request):
    def db_dependency():
        with sessions() as db:
            yield db

    owner, other = uuid4(), uuid4()
    email = f"{owner}@example.com"
    unbound = getattr(request, "param", None) == "unbound"
    provider = Provider()
    settings = GoWASettings(
        _env_file=None,
        management_enabled=True,
        base_url="https://gowa.test",
        devices={
            "test-slot": {
                "api_key": "a" * 32,
                "webhook_secret": "b" * 32,
                "manage_session": True,
                **({"pairing_owner": email, "pairing_number": PHONE} if unbound else {}),
            }
        },
    )
    transport = httpx.MockTransport(provider.handle)

    def mock_client(*args, **kwargs):
        return GoWAClient(*args, **kwargs, transport=transport)

    now = datetime.now(UTC)
    tokens = {}
    with sessions.begin() as db:
        for user_id in (owner, other):
            db.add(
                User(
                    id=user_id,
                    email=f"{user_id}@example.com",
                    full_name="Fixture",
                    hashed_password="-",
                )
            )
        db.flush()
        for label, user, stamp in (
            ("owner", owner, now),
            ("second_session", owner, now),
            ("other_owner", other, now),
            ("trusted", owner, None),
            ("stale", owner, now - timedelta(minutes=8)),
        ):
            token = tokens[label] = generate_session_token()
            db.add(
                UserSession(
                    user_id=user,
                    token_hash=hash_session_token(token),
                    last_activity_at=now,
                    expires_at=now + timedelta(hours=1),
                    mfa_verified_at=stamp,
                )
            )
    if not unbound:
        with sessions() as db:
            associate_gowa(db, settings, slot="test-slot", email=email, number=PHONE, reserve=True)
    with sessions() as db:
        account_id = db.scalar(select(WhatsAppAccount.id).where(WhatsAppAccount.user_id == owner))
    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_db: db_dependency,
                management_settings: lambda: settings,
                get_auth_settings: lambda: AuthSettings(
                    _env_file=None, csrf_trusted_origins=[ORIGIN]
                ),
            },
        ),
        patch("app.whatsapp.gowa_connection_router.GoWAClient", side_effect=mock_client),
        patch("app.whatsapp.gowa_service.GoWAClient", side_effect=mock_client),
    ):
        browser = TestClient(app, base_url=ORIGIN)

        def request(action=None, *, session="owner", confirmation=False, origin=ORIGIN):
            browser.cookies.set(SESSION_COOKIE, tokens[session])
            if action == "setup":
                return browser.post(f"{ROOT}/setup", headers={"Origin": origin})
            path = f"{ROOT}/{account_id}"
            return (
                browser.get(path)
                if action is None
                else browser.post(
                    f"{path}/{action}",
                    headers={"Origin": origin},
                    json={"confirm": confirmation},
                )
            )

        yield request, browser, provider, account_id, owner, settings, email


@pytest.mark.parametrize("lab", ["unbound"], indirect=True)
def test_unbound_owner_can_start_pairing_only_for_designated_slot(lab, sessions):
    request, browser, provider, _, owner, _, _ = lab
    assert request("setup", session="other_owner").status_code == 404
    assert browser.get(f"{ROOT}/setup").json() == {"enabled": True, "number": None}
    assert request("setup", session="trusted").status_code == 403
    assert request("setup", origin="https://wrong.test").status_code == 403
    assert not provider.requests
    assert browser.get(ROOT).json() == []
    assert browser.get(f"{ROOT}/setup").json() == {"enabled": True, "number": PHONE}

    response = request("setup")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    account = response.json()["account"]
    assert account["number"] == PHONE and account["manageable"]
    assert b64decode(response.json()["connection"]["qr"]["png"]) == PNG
    assert "test-slot" not in response.text
    assert browser.get(ROOT).json() == [account]
    with sessions() as db:
        assert gowa_account(db, user_id=owner, slot="test-slot") is None
    assert request("setup").status_code == 409
    assert provider.requests.count(("GET", "/devices/test-slot/login")) == 1


def test_pairing_refresh_and_binding_require_matching_owner_session_and_number(lab, sessions):
    request, browser, provider, account_id, owner, _, _ = lab
    assert request().json()["state"] == "qr_required"
    assert browser.get(ROOT).json() == [
        {"id": str(account_id), "number": PHONE, "manageable": True}
    ]
    issued = request("pair")
    assert issued.status_code == 200
    assert issued.headers["Cache-Control"] == "no-store"
    assert b64decode(issued.json()["qr"]["png"]) == PNG
    assert "private" not in issued.text and "test-slot" not in issued.text
    assert request("pair").status_code == 409

    with sessions.begin() as db:
        account = db.get(WhatsAppAccount, account_id)
        assert not account.is_active
        account.gowa_pairing_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert request("pair").json()["qr"]
    assert provider.requests.count(("GET", "/devices/test-slot/login")) == 2

    provider.paired("12025550102@s.whatsapp.net")
    assert request("verify").json()["state"] == "mismatch"
    assert "12025550102" not in request().text
    with sessions() as db:
        assert gowa_account(db, user_id=owner, slot="test-slot") is None
    provider.paired()
    assert request().json()["state"] == "verification_required"
    assert request("verify", session="second_session").status_code == 409
    assert request("verify").json()["connected_number"] == PHONE
    assert request().json()["state"] == "connected"


def test_late_pairing_and_ambiguous_qr_do_not_activate_binding(lab, sessions):
    request, _, provider, account_id, _, _, _ = lab
    provider.login_failure = True
    assert request("pair").json()["state"] == "unavailable"
    assert request("pair").status_code == 409
    provider.paired()
    assert request("verify").status_code == 409
    with sessions.begin() as db:
        account = db.get(WhatsAppAccount, account_id)
        assert not account.is_active and account.gowa_pairing_session_id is None
        account.gowa_pairing_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    provider.jid, provider.connected, provider.logged_in = "", False, False
    provider.login_failure = False
    assert request("pair").json()["qr"]
    with sessions.begin() as db:
        db.get(WhatsAppAccount, account_id).gowa_pairing_expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
    provider.paired()
    assert request("verify").status_code == 409
    assert request("pair").json()["state"] == "verification_required"


def test_reconnect_and_confirmed_disconnect_preserve_account(lab, sessions):
    request, _, provider, account_id, owner, settings, email = lab
    provider.paired()
    with sessions() as db:
        associate_gowa(db, settings, slot="test-slot", email=email, number=PHONE)
    assert request("reconnect").json()["state"] == "connected"
    assert ("POST", "/devices/test-slot/reconnect") not in provider.requests
    provider.connected = provider.logged_in = False
    assert request().json()["state"] == "disconnected"
    assert request("reconnect").json()["state"] == "reconnecting"
    provider.logged_in = True
    assert request().json()["state"] == "connected"
    assert request("disconnect").status_code == 409
    assert ("POST", "/devices/test-slot/logout") not in provider.requests
    with sessions.begin() as db:
        user = db.get(User, owner)
        user.auto_send_gowa_account_id = account_id
        user.auto_send_started_at = datetime.now(UTC)
        user.auto_send_recipient = PHONE
    assert request("disconnect", confirmation=True).json()["state"] == "qr_required"
    with sessions() as db:
        assert db.get(WhatsAppAccount, account_id).is_active is False
        assert db.get(User, owner).auto_send_gowa_account_id is None
    assert ("GET", "/devices/test-slot/login") not in provider.requests


def test_cross_owner_csrf_mfa_and_read_only_slots_never_reach_provider(lab, sessions):
    request, browser, provider, _, _, settings, _ = lab
    assert request(session="other_owner").status_code == 404
    assert browser.get(ROOT).json() == []
    assert request("pair", session="other_owner").status_code == 404
    assert request("pair", session="trusted").status_code == 403
    assert request("pair", session="stale").status_code == 403
    assert request("pair", origin="https://outside.test").status_code == 403
    settings.devices["test-slot"].manage_session = False
    assert request("pair").status_code == 403
    assert not provider.requests

    with sessions() as db, pytest.raises(WhatsAppAssociationError):
        associate_gowa(
            db,
            settings,
            slot="test-slot",
            email="unknown@example.test",
            number=PHONE,
        )
    assert not provider.requests
