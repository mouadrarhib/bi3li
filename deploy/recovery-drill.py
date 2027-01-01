"""Exercise the encrypted backup and PITR runbook with disposable Docker projects."""

import argparse
import hmac
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Network
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import pyotp
from staging_smoke_support import API, LocalStack, fixtures


def enroll(stack: LocalStack, client: httpx.Client, email: str, password: str) -> None:
    state = client.post(f"{API}/auth/login", json={"email": email, "password": password})
    step = state.raise_for_status().json()["status"]
    if step == "mfa_setup_required":
        client.post(f"{API}/auth/mfa/setup").raise_for_status()
    else:
        assert step == "mfa_required"
    secret = stack.python("""
import sys
from cryptography.fernet import Fernet
from sqlalchemy import select
from app.auth.models import MFAFactor, User
from app.core.config import AuthSettings
from app.db.session import get_session_factory
with get_session_factory()() as db:
    factor = db.scalar(select(MFAFactor).join(User).where(User.email == sys.argv[1]))
    cipher = Fernet(AuthSettings().mfa_encryption_key.get_secret_value())
    print(cipher.decrypt(factor.encrypted_secret.encode()).decode())
""", email)
    totp = pyotp.TOTP(secret)
    attempt = time.time()
    response = client.post(f"{API}/auth/mfa/verify", json={"code": totp.at(attempt)})
    # A slow fixture request can cross into the next TOTP period.
    if response.status_code == 401 and time.time() // totp.interval > attempt // totp.interval:
        response = client.post(f"{API}/auth/mfa/verify", json={"code": totp.now()})
    response.raise_for_status()


def send_webhook(client: httpx.Client, key: bytes, *, messages=(), statuses=()) -> None:
    data = {"metadata": {"display_phone_number": "12025550101", "phone_number_id": "456"},
            "messages": list(messages), "statuses": list(statuses)}
    body = json.dumps({"object": "whatsapp_business_account", "entry": [
        {"id": "123", "changes": [{"field": "messages", "value": data}]},
    ]}).encode()
    signature = hmac.digest(key, body, "sha256").hex()
    client.post(f"{API}/whatsapp/webhook", content=body,
                headers={"X-Hub-Signature-256": f"sha256={signature}"}).raise_for_status()


def message(id_: str, sender: str = "12025550100", *, voice: bool = False) -> dict:
    body = {"id": f"wamid.{id_}", "from": sender, "timestamp": str(int(time.time()))}
    if voice:
        return {**body, "type": "audio", "audio": {"id": "1001", "mime_type": "audio/ogg", "voice": True}}
    return {**body, "type": "text", "text": {"body": id_}}


def wait_for(probe, timeout=75):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(0.5)
    raise AssertionError("Recovery probe did not reach its expected state")


def thread(client, sender="12025550100"):
    items = client.get(f"{API}/conversations").raise_for_status().json()["items"]
    return next((item for item in items if item["contact"]["phone_number"] == sender), None)


def history(client, conversation):
    return client.get(f"{API}/conversations/{conversation}/messages").raise_for_status().json()["items"]


def verify(source: LocalStack, restored: LocalStack, directory: Path, *, browser: bool) -> None:
    owner, staff = "operator@example.com", "staff@example.com"
    password = token_hex(24)
    key = (directory / "meta_app").read_bytes()
    source.recovery("prepare")
    source.compose("up", "-d", "--no-build", "--wait", "db")
    source.compose("run", "--rm", "--no-deps", "migrate")
    source.compose("run", "--rm", "--no-deps", "migrate", "python", "-m", "alembic", "check")
    source.start()
    source.python("""
import sys
from sqlalchemy import text
from app.auth.schemas import AdminCredentials
from app.auth.service import create_admin
from app.core.config import WhatsAppSettings
from app.db.session import get_session_factory
from app.whatsapp.service import associate_account
factory = get_session_factory()
with factory() as db:
    for email in sys.argv[1:3]:
        create_admin(db, AdminCredentials(email=email, full_name="Recovery operator", password=sys.argv[3]))
with factory.begin() as db:
    db.execute(text("UPDATE users SET is_admin=false WHERE email=:email"), {"email":sys.argv[2]})
with factory() as db:
    associate_account(db, WhatsAppSettings(), sys.argv[1])
""", owner, staff, password)
    with source.client() as client:
        enroll(source, client, owner, password)
        old_session = client.cookies.get("bi3li_session")
        send_webhook(client, key, messages=[message("voice", voice=True)])
        send_webhook(client, key, messages=[message("erase", "12025550109")])
        conversation = wait_for(lambda: thread(client))["id"]
        erased = wait_for(lambda: thread(client, "12025550109"))["contact"]["id"]
        owner_id = client.get(f"{API}/auth/me").raise_for_status().json()["id"]

        def voice():
            for item in history(client, conversation):
                for asset in item["attachments"]:
                    if (asset.get("transcription") or {}).get("status") == "completed":
                        return asset
            return None

        asset = wait_for(voice)
        attachment = asset["id"]
        content = f"{API}/conversations/attachments/{attachment}/content"
        original = client.get(content).raise_for_status().content
        source.python("""
import sys
from pathlib import Path
from uuid import UUID
root = Path("/var/lib/bi3li/media")
(root / ".drill-hardlink").hardlink_to(root / UUID(sys.argv[1]).hex)
""", attachment)
        step = client.get(f"{API}/conversations/{conversation}/fiche").raise_for_status().json()["revision"]
        client.post(f"{API}/conversations/{conversation}/fiche/sales", json={
            "expected_revision": step, "entry": {"kind": "task", "action": "follow_up",
                "title": "Synthetic follow-up", "status": "scheduled",
                "due_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()},
        }).raise_for_status()
        wait_for(lambda: client.get(f"{API}/notifications/unread").json()["unread"] == 1)
        send_path = f"{API}/conversations/{conversation}/messages"
        first_key = {"Idempotency-Key": str(uuid4())}
        first = client.post(send_path, json={"content": "Fixture A"}, headers=first_key)
        repeated = client.post(send_path, json={"content": "Fixture A"}, headers=first_key)
        second = client.post(send_path, json={"content": "Fixture B"},
                             headers={"Idempotency-Key": str(uuid4())})
        assert first.status_code == second.status_code == 202 and repeated.status_code == 200
        assert first.json()["id"] == repeated.json()["id"]
        accepted = (directory / "accepted").read_text().splitlines()
        assert accepted == [first.json()["id"], second.json()["id"]]
        send_webhook(client, key, statuses=[{
            "id": "wamid.fixture-provider", "status": "sent", "timestamp": str(int(time.time())),
            "recipient_id": "12025550100", "biz_opaque_callback_data": accepted[0],
        }])
        source.recovery("backup")
        source.recovery("check")
        backup = next(iter((source.repo / "sets").iterdir()))
        assert all(not path.read_bytes().startswith((b"PGDMP", b"PG_VERSION")) for path in backup.iterdir())
        probe = subprocess.run(
            ["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--no-symkey-cache",
             "--passphrase", "wrong-fixture-key", "--decrypt", str(backup / "media.tar.gpg")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        assert probe.returncode != 0
        fixture_config = source.run(
            "bash", "-o", "pipefail", "-ec",
            'gpg --batch --quiet --pinentry-mode loopback --no-symkey-cache '
            '--passphrase-file "$BI3LI_BACKUP_KEY_FILE" --decrypt "$1" | tar -t -f -',
            "config-inspection", str(backup / "config.tar.gpg"), capture=True,
        )
        assert {"db_admin", "db_app", "db_migrate", "mfa", "meta_access", "deepseek_key"} <= set(
            fixture_config.splitlines()
        )
        step = client.get(f"{API}/conversations/{conversation}/fiche").raise_for_status().json()["revision"]
        client.post(f"{API}/conversations/{conversation}/fiche/sales", json={
            "expected_revision": step, "entry": {"kind": "task", "action": "follow_up",
                "title": "Due during recovery", "status": "scheduled",
                "due_at": (datetime.now(UTC) + timedelta(seconds=35)).isoformat()},
        }).raise_for_status()
        send_webhook(client, key, messages=[message("retained-after-base", "12025550108")])
        cutoff = source.sql("SELECT clock_timestamp()").strip().replace(" ", "T").replace("+00", "Z")
        send_webhook(client, key, messages=[message("lost-after-cutoff", "12025550107")])
        last_write = source.sql("SELECT clock_timestamp()").strip()
        wal = source.sql("SELECT pg_walfile_name(pg_current_wal_insert_lsn())").strip()
        source.sql("SELECT pg_switch_wal()")
        wait_for(lambda: (source.repo / "wal" / f"{wal}.gpg").is_file())

    source.compose("stop", "web", "api", "transcription")
    plan = source.oneoff("""
import subprocess, sys
from pathlib import Path
base=[sys.executable,"-m","app.customer_data.cli"]
plan=Path("/tmp/erase.json")
subprocess.run(base+["plan-erasure","--owner",sys.argv[1],"--contact",sys.argv[2],"--output",str(plan)],check=True)
subprocess.run(base+["apply-erasure","--plan",str(plan),"--confirm"],check=True)
print(plan.read_text())
""", owner_id, erased)
    source.recovery("mirror", remote=str(restored.repo) + "/")
    started = time.monotonic()
    restored.recovery("restore", backup.name, cutoff)
    print(f"PASS: encrypted off-host-style copy and WAL replay to UTC target in {time.monotonic()-started:.2f}s", flush=True)
    assert restored.sql("SELECT count(*) FROM recovery_codes WHERE used_at IS NULL") == "0"

    restored.oneoff("""
import json, subprocess, sys
from pathlib import Path
path = Path("/tmp/reconcile.json")
path.write_text(sys.argv[1])
subprocess.run([sys.executable,"-m","app.customer_data.cli","apply-erasure","--plan",str(path),
                "--confirm","--reconcile-restored"],check=True)
""", plan)
    restored.oneoff("""
import subprocess, sys
from pathlib import Path
from uuid import UUID
root=Path("/var/lib/bi3li/media")
actual=root/UUID(sys.argv[1]).hex
spare=root/".drill-hardlink"
assert actual.samefile(spare)
actual.unlink()
audit=[sys.executable,"-m","app.operations.cli","audit-media"]
assert subprocess.run(audit).returncode == 1
actual.hardlink_to(spare)
subprocess.run(audit,check=True)
""", attachment)
    restored.compose("run", "--rm", "--no-deps", "ops", "python", "-m", "app.commercial.refresh",
                     "--batch-size", "1", "--max-batches", "1")
    assert int(restored.sql("SELECT count(*) FROM conversations c LEFT JOIN commercial_projections p "
                           "ON p.conversation_id=c.id WHERE p.format IS DISTINCT FROM 3")) > 0
    restored.start()
    print(f"Restore to healthy API, after erasure and media reconciliation: {time.monotonic()-started:.2f}s", flush=True)
    restored.compose("kill", "-s", "KILL", "transcription")
    restored.sql("""
        UPDATE message_transcriptions SET status='processing', transcription_text=NULL,
        detected_language=NULL, processing_duration=NULL, available_at=now()-interval '1 minute',
        claim_token=gen_random_uuid()
    """)
    restored.compose("up", "-d", "--no-build", "transcription")

    with restored.client() as client, restored.client() as nonadmin:
        assert client.get(f"{API}/auth/me", headers={"Cookie": f"bi3li_session={old_session}"}).status_code == 401
        enroll(restored, client, owner, password)
        enroll(restored, nonadmin, staff, password)
        assert nonadmin.get(f"{API}/operations").status_code == 403
        assert thread(client, "12025550107") is None
        assert thread(client, "12025550108") is not None
        assert thread(client, "12025550109") is None
        send_webhook(client, key, messages=[message("erase", "12025550109"), message("voice", voice=True)])
        assert thread(client, "12025550109") is None
        assert len(history(client, conversation)) == 3
        assert client.get(content).raise_for_status().content == original
        wait_for(voice)
        wait_for(lambda: restored.sql("SELECT count(*) FROM commercial_projections "
                                      "WHERE built_generation IS DISTINCT FROM generation").strip() == "0")
        wait_for(lambda: client.get(f"{API}/notifications/unread").raise_for_status().json()["unread"] == 2)
        titles = [notice["title"] for notice in client.get(f"{API}/notifications").raise_for_status().json()["items"]]
        assert sorted(titles) == ["Due during recovery", "Synthetic follow-up"]

        status_path = f"{API}/operations"
        status = client.get(status_path).raise_for_status().json()
        assert status["recovery_hold"] and status["unknown_unreviewed"] == 2
        assert {row["message_id"]: row["status"] for row in status["sends"]} == {
            accepted[0]: "sent", accepted[1]: "pending",
        }
        if browser:
            restored.verify_page(client.cookies.get("bi3li_session"))
        approval = f"{status_path}/recovery/approve"
        assert client.post(approval, json={"confirmation": "RECONCILED"}).status_code == 409
        send_webhook(client, key, statuses=[{
            "id": "wamid.fixture-provider", "status": "delivered", "timestamp": str(int(time.time())),
            "recipient_id": "12025550100", "biz_opaque_callback_data": accepted[0],
        }])
        assert client.get(status_path).raise_for_status().json()["unknown_unreviewed"] == 1
        review = f"{status_path}/sends/{accepted[1]}/review"
        decision = {"disposition": "unresolved_do_not_resend"}
        assert nonadmin.put(review, json=decision).status_code == 403
        assert client.put(review, json=decision).status_code == 204
        assert client.post(approval, json={"confirmation": "RECONCILED"}).status_code == 204
        assert client.get(status_path).raise_for_status().json()["recovery_hold"] is False
        assert client.post(
            send_path, json={"content": "Must stay disabled in recovery"},
            headers={"Idempotency-Key": str(uuid4())},
        ).status_code == 503
        assert (directory / "accepted").read_text().splitlines() == accepted
    print("PASS: erased replay, preserved hard links and bytes, missing-file detection, revoked session, "
          "ASR worker recovery, projection backfill, notification recovery and protected send reconciliation",
          flush=True)
    print(f"Restore through final operational verification: {time.monotonic()-started:.2f}s", flush=True)
    cutoff_at = datetime.fromisoformat(cutoff)
    loss_window = (datetime.fromisoformat(last_write) - cutoff_at).total_seconds()
    print(f"RPO fixture: one later acknowledged inbound intentionally excluded, {loss_window:.3f}s "
          f"between UTC target and final measured source write; no loss among the tested pre-target records.",
          flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--release", default="v1-rc-final")
    parser.add_argument("--source-port", type=int, default=20443)
    parser.add_argument("--restore-port", type=int, default=21443)
    parser.add_argument("--proxy-subnet", type=IPv4Network, default=IPv4Network("10.203.85.0/28"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bi3li124-", ignore_cleanup_errors=True) as temporary:
        directory = Path(temporary)
        source, restored = fixtures(
            directory, args.sample, args.proxy_subnet, args.source_port, args.restore_port,
            release=args.release,
        )
        (directory / "deepseek_key").touch(mode=0o600)
        (directory / "deepseek_key").write_text(token_hex(32))
        try:
            verify(source, restored, directory, browser=args.browser)
        finally:
            restored.compose("down")
            source.compose("stop", "db")
            if (source.repo / "wal").exists():
                source.compose("run", "--rm", "--no-deps", "-T", "--user", "root",
                               "--entrypoint", "chown", "db",
                               f"{os.getuid()}:{os.getgid()}", "/backup/wal")
            source.compose("down")


if __name__ == "__main__":
    main()
