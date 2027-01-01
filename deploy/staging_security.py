"""Security checks called by the synthetic Docker smoke test."""

import base64

from websockets.exceptions import ConnectionClosed, InvalidStatus

API = "/api/v1"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgaGAAAAEEAIFw9selAAAAAElFTkSuQmCC"
)


def verify_isolation(owner, other, socket, conversation, attachment_id, execute) -> None:
    owner_id = owner.get(f"{API}/auth/me").raise_for_status().json()["id"]
    thread = f"{API}/conversations/{conversation}"
    detail = owner.get(thread).raise_for_status().json()
    account = execute("""
import sys
from sqlalchemy import text
from app.db.session import get_session_factory
with get_session_factory()() as db:
    print(db.scalar(text("SELECT whatsapp_account_id FROM conversations WHERE id=:id"),
                    {"id": sys.argv[1]}))
""", conversation)
    contact = detail["contact"]["id"]
    message_id = owner.get(f"{thread}/messages").raise_for_status().json()["items"][0]["id"]
    for path in (thread, f"{thread}/messages", f"{thread}/fiche", f"{thread}/prepared-reply"):
        assert other.get(path).status_code == 404, path
    assert other.post(f"{API}/transcription/attachments/{attachment_id}").status_code == 404
    bad_save = other.post(f"{thread}/fiche/sales", json={"expected_revision": 0, "entry": {
        "kind": "task", "action": "quotation", "status": "pending", "title": "Foreign write",
    }})
    assert bad_save.status_code == 404
    assert other.get(f"{API}/conversations", params={"account_id": account}).json()["items"] == []
    for path in ("actions", "summary", "summary/active_conversations"):
        report = other.get(f"{API}/commercial/{path}", params={"account_id": account})
        assert report.status_code in (200, 404)
        assert all(value not in report.text for value in (conversation, owner_id, account, message_id))

    with socket(other) as other_ws:
        label = owner.post(f"{API}/labels", json={"name": "Private label", "color": "blue"})
        label_id = label.raise_for_status().json()["id"]
        assert owner.put(f"{API}/contacts/{contact}/labels/{label_id}").status_code == 204
        try:
            other_ws.recv(timeout=1)
        except TimeoutError:
            pass
        else:
            raise AssertionError("Another owner's label event reached the WebSocket")
    assert other.patch(f"{API}/labels/{label_id}", json={"name": "Foreign edit"}).status_code == 404
    assert other.put(f"{API}/contacts/{contact}/labels/{label_id}").status_code == 404
    assert label_id not in other.get(f"{API}/labels").text

    resource = owner.post(f"{API}/resources", json={"title": "Private resource", "category": "Test"})
    library = f'{API}/resources/{resource.raise_for_status().json()["id"]}'
    item = owner.post(f"{library}/items", json={"text": "Owner-only resource text"})
    item_path = f'{library}/items/{item.raise_for_status().json()["id"]}'
    for path in (library, f"{library}/items", item_path, f"{item_path}/preview"):
        assert other.get(path).status_code == 404, path
    assert other.patch(item_path, json={"text": "Foreign edit"}).status_code == 404
    print("PASS: cross-owner conversation, messages, transcription, fiche, labels, resources, "
          "Pilotage and WebSocket", flush=True)


def verify_limits(owner, other, socket, webhook, attachments, wait_for, execute, compose) -> None:
    item = owner.get(f"{API}/resources").raise_for_status().json()
    resource_id = (item["items"] if isinstance(item, dict) else item)[0]["id"]
    upload = f"{API}/resources/{resource_id}/items/upload"
    response = owner.post(upload, files={"file": ("false.png", b"not a PNG", "image/png")})
    assert response.status_code == 415
    quarantined = execute("""
from pathlib import Path
directory = Path("/var/lib/bi3li/media/.quarantine")
assert directory.stat().st_mode & 0o777 == 0o700
items = list(directory.iterdir())
assert len(items) == 1 and items[0].stat().st_mode & 0o777 == 0o600
print(items[0].name)
""")
    assert b"not a PNG" not in owner.get(f"/.quarantine/{quarantined}").content
    assert owner.post(upload, files={"file": ("sensitive.pdf", b"%PDF-1.7", "application/pdf")}).status_code == 415
    assert owner.post(upload, files={"file": ("large.png", b"x" * 69000, "image/png")}).status_code == 413
    image = owner.post(upload, files={"file": ("../../escape.png", PNG, "image/png")})
    assert image.raise_for_status().json()["filename"] == "escape.png"
    preview = owner.get(f'{API}/resources/{resource_id}/items/{image.json()["id"]}/preview?download=true')
    assert preview.raise_for_status().content == PNG
    assert preview.headers["content-disposition"] == 'attachment; filename="escape.png"'
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.headers["cache-control"] == "no-store"
    assert owner.get(f"{API}/conversations/attachments/not-a-uuid/content").status_code == 422
    assert owner.get(f"{API}/conversations/attachments/%2e%2e%2fescape/content").status_code in (404, 422)
    asset = attachments()["1001"]["id"]
    execute("""
import sys
from pathlib import Path
root = Path("/var/lib/bi3li/media")
file = root / sys.argv[1].replace("-", "")
file.rename(root / ".staging-attachment-original")
file.symlink_to(root / ".smoke-hardlink")
""", asset)
    try:
        assert owner.get(f"{API}/conversations/attachments/{asset}/content").status_code == 404
    finally:
        execute("""
import sys
from pathlib import Path
root = Path("/var/lib/bi3li/media")
(root / ".staging-attachment-original").replace(root / sys.argv[1].replace("-", ""))
(root / ".smoke-hardlink").unlink()
""", asset)

    execute("""
from pathlib import Path
with Path("/var/lib/bi3li/media/.staging-padding").open("xb") as file:
    file.truncate(2000000)
""")
    try:
        assert owner.post(upload, files={"file": ("valid.png", PNG, "image/png")}).status_code == 503
    finally:
        execute('from pathlib import Path; Path("/var/lib/bi3li/media/.staging-padding").unlink()')

    compose("exec", "-d", "transcription", "python", "-c", """
import fcntl
import time
from pathlib import Path
root = Path("/var/lib/bi3li/media")
with (root / ".asr-slot-0").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    ready = root / ".staging-asr-held"
    ready.touch()
    try:
        time.sleep(8)
    finally:
        ready.unlink()
""")
    wait_for(lambda: execute(
        'from pathlib import Path; print(int(Path("/var/lib/bi3li/media/.staging-asr-held").exists()))'
    ) == "1")
    assert owner.post(f"{API}/transcription/attachments/{asset}").status_code == 429
    webhook(owner, "1003")
    wait_for(lambda: (attachments().get("1003", {}).get("transcription") or {}).get("status") == "failed")
    overlong = attachments()["1003"]["id"]
    response = owner.post(f"{API}/transcription/attachments/{overlong}")
    assert response.status_code == 422 and "duration limit" in response.text

    with socket(owner):
        try:
            with socket(owner):
                raise AssertionError("Second WebSocket exceeded the owner's connection limit")
        except InvalidStatus as error:
            assert error.response.status_code == 403
        with socket(other):
            pass
    with socket(owner):
        pass

    assert owner.post(f"{API}/labels", headers={"Origin": "https://untrusted.invalid"},
                      json={"name": "Must not write", "color": "red"}).status_code == 403
    assert owner.get("/openapi.json").headers["content-type"].startswith("text/html")
    assert owner.get(f"{API}/notifications", params={"limit": "secret-validation-marker"}).status_code == 422
    assert "secret-validation-marker" not in owner.get(
        f"{API}/notifications", params={"limit": "secret-validation-marker"}
    ).text
    found_limit = False
    # Two windows' worth also covers a reset of the bucket inherited from earlier probes.
    for _ in range(31):
        result = owner.get(f"{API}/commercial/actions")
        if result.status_code == 429:
            assert int(result.headers["retry-after"]) > 0
            found_limit = True
            break
        result.raise_for_status()
    assert found_limit
    owner.get(f"{API}/conversations").raise_for_status()
    other.get(f"{API}/commercial/actions").raise_for_status()

    for i in range(6):
        response = other.post(
            f"{API}/auth/login", json={"email": "unknown@example.com", "password": "wrong-password"},
            headers={"X-Forwarded-For": f"203.0.113.{i + 10}"},
        )
        assert response.status_code in (401, 429)
    assert response.status_code == 429 and "retry-after" in response.headers

    alert = owner.get(f"{API}/notifications").raise_for_status().json()["items"][0]["id"]
    assert other.patch(f"{API}/notifications/{alert}", json={"read": True}).status_code == 404
    cookie = other.cookies.get("bi3li_session")
    with socket(other) as ws:
        assert other.post(f"{API}/auth/logout").status_code == 204
        assert other.get(f"{API}/auth/me", headers={"Cookie": f"bi3li_session={cookie}"}).status_code == 401
        try:
            ws.recv(timeout=19)
        except ConnectionClosed as closed:
            assert closed.rcvd and closed.rcvd.code == 1008
        else:
            raise AssertionError("Revoked WebSocket did not close")
    print("PASS: quarantine, path/filename safety, PDF block, upload/storage/ASR limits, "
          "origin, rate limits, notifications and session revocation", flush=True)


def verify_erasure(owner, webhook, conversation, compose) -> None:
    owner_id = owner.get(f"{API}/auth/me").raise_for_status().json()["id"]
    contact = owner.get(f"{API}/conversations/{conversation}").raise_for_status().json()["contact"]["id"]
    compose("stop", "api", "transcription")
    script = """
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile
from sqlalchemy import select
from app.auth.models import UserSession
from app.conversations.models import Conversation
from app.db.session import get_session_factory
from app.notifications.push_models import PushDelivery, PushSubscription

owner, contact, conversation = sys.argv[1:]
owner_id = UUID(owner)
sessions = get_session_factory()
with sessions.begin() as db:
    session_id = db.scalar(select(UserSession.id).where(UserSession.user_id == owner_id))
    target_id = db.scalar(select(Conversation.id).where(
        Conversation.id == UUID(conversation), Conversation.user_id == owner_id,
    ))
    assert target_id is not None
    device = PushSubscription(
        user_id=owner_id, session_id=session_id, endpoint="https://web.push.apple.com/synthetic",
        p256dh="fixture", auth="fixture",
    )
    db.add(device)
    db.flush()
    device_id = device.id
    db.add(PushDelivery(
        user_id=owner_id, subscription_id=device_id, conversation_id=target_id,
        source_id=uuid4(), kind="incoming_message",
    ))
base = [sys.executable, "-m", "app.customer_data.cli"]
scope = ["--owner", owner, "--contact", contact]
subprocess.run(base + ["export", *scope, "--output", "/tmp/export.zip"], check=True)
with ZipFile("/tmp/export.zip") as archive:
    rows = json.loads(archive.read("customer.json"))
    assert len(rows["messages"]) == 3 and len(rows["message_transcriptions"]) == 3
    assert rows["customer_intelligence_entries"] and rows["commercial_projections"]
    assert len(rows["push_deliveries"]) == 1 and "push_subscriptions" not in rows
    assert sum(name.startswith("media/") for name in archive.namelist()) == 3
assert Path("/tmp/export.zip").stat().st_mode & 0o777 == 0o600
subprocess.run(base + ["preview-retention"], check=True, capture_output=True)
subprocess.run(base + ["plan-erasure", *scope, "--output", "/tmp/plan.json"], check=True)
apply = base + ["apply-erasure", "--plan", "/tmp/plan.json", "--confirm"]
assert subprocess.run(apply, capture_output=True).returncode != 0
os.environ["BI3LI_RETENTION_ALLOW_ERASURE"] = "true"
subprocess.run(apply, check=True)
subprocess.run(apply, check=True)
with sessions() as db:
    assert db.get(PushSubscription, device_id) is not None
    assert db.scalar(select(PushDelivery.id).where(PushDelivery.subscription_id == device_id)) is None
assert not any(
    (Path("/var/lib/bi3li/media") / value.replace("-", "")).exists()
    for value in json.loads(Path("/tmp/plan.json").read_text())["attachments"]
)
"""
    compose("run", "--rm", "--no-deps", "-T", "api", "python", "-", owner_id, contact, conversation,
            stdin=script.encode())
    compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
    webhook(owner, "1001")
    assert owner.get(f"{API}/conversations/{conversation}").status_code == 404
    assert owner.get(f"{API}/conversations").raise_for_status().json()["items"] == []
    assert owner.get(f"{API}/notifications/unread").raise_for_status().json()["unread"] == 0
    owner.get(f"{API}/resources").raise_for_status()
    print("PASS: export, read-only retention preview, approval-gated idempotent synthetic erasure, "
          "and suppression of erased webhook replay", flush=True)
