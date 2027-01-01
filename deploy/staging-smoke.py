"""Run a synthetic HTTPS/Compose smoke test from the repository root."""

import argparse
import base64
import hmac
import json
import os
import ssl
import subprocess
import time
import wave
from datetime import UTC, datetime, timedelta
from io import BytesIO
from ipaddress import IPv4Network
from pathlib import Path
from secrets import token_hex, token_urlsafe
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from staging_security import verify_erasure, verify_isolation, verify_limits
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parent.parent
API = "/api/v1"
PASSWORD = token_urlsafe(24)
OWNER = "owner@example.com"
OTHER = "other@example.com"


def run(*args: str, stdin: bytes | None = None, capture: bool = False) -> bytes:
    return subprocess.run(
        args, cwd=ROOT, input=stdin, stdout=subprocess.PIPE if capture else None, check=True
    ).stdout or b""


def provision(
    directory: Path, sample: Path, release: str, models: Path, port: int, subnet: IPv4Network,
) -> Path:
    for name in ("db_admin", "db_app", "db_migrate", "meta_access", "meta_app", "meta_verify"):
        (directory / name).write_text(token_hex(32))
        (directory / name).chmod(0o444)
    (directory / "mfa").write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
    (directory / "mfa").chmod(0o444)
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/CN=graph.facebook.com",
         "-addext", "subjectAltName=DNS:graph.facebook.com,DNS:lookaside.fbsbx.com",
         "-keyout", str(directory / "meta.key"), "-out", str(directory / "meta.pem")],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for name in ("meta.key", "meta.pem"):
        (directory / name).chmod(0o444)
    def encode_voice(data: bytes) -> bytes:
        return run(
            "docker", "run", "--rm", "--network", "none", "-i", "--entrypoint", "ffmpeg",
            f"bi3li/backend:{release}", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
            "-c:a", "libopus", "-f", "ogg", "pipe:1", stdin=data, capture=True,
        )

    (directory / "voice.ogg").write_bytes(encode_voice(sample.read_bytes()))
    with wave.open(str(sample)) as original, BytesIO() as buffer:
        with wave.open(buffer, "wb") as combined:
            combined.setparams(original.getparams())
            combined.writeframes(original.readframes(original.getnframes()) * 3)
        (directory / "long.ogg").write_bytes(encode_voice(buffer.getvalue()))
    for name in ("voice.ogg", "long.ogg"):
        (directory / name).chmod(0o444)
    env = directory / "staging.env"
    env.write_text(
        f"BI3LI_RELEASE={release}\nBI3LI_HTTP_PORT={port - 1}\nBI3LI_HTTPS_PORT={port}\n"
        f"BI3LI_ORIGIN=https://localhost:{port}\nBI3LI_BIND_IP=127.0.0.1\n"
        f"BI3LI_SECRETS_DIR={directory}\nBI3LI_ASR_MODEL_DIR={models}\n"
        f"BI3LI_PROXY_SUBNET={subnet}\nBI3LI_PROXY_IP={subnet[2]}\n"
        f"BI3LI_API_PROXY_IP={subnet[3]}\n"
        "ASR_MAX_AUDIO_SECONDS=5\nBI3LI_MEDIA_MAX_UPLOAD_BYTES=65536\n"
        "BI3LI_MEDIA_MAX_STORAGE_BYTES=2000000\nBI3LI_PROTECTION_WEBSOCKET_PER_OWNER=1\n"
        "BI3LI_PROTECTION_EXPENSIVE_ATTEMPTS=15\n"
        "META_WABA_ID=123\nMETA_PHONE_NUMBER_ID=456\nMETA_DISPLAY_NUMBER=12025550101\n"
        "META_AUTHORIZED_RECIPIENT=12025550100\nMETA_API_VERSION=v99.0\n"
    )
    (directory / "mock.yaml").write_text(f"""
services:
  api:
    environment:
      SSL_CERT_FILE: /fixture/meta.pem
    volumes:
      - {directory}/meta.pem:/fixture/meta.pem:ro,z
  meta-mock:
    image: bi3li/backend:{release}
    entrypoint: [python, /fixture/staging-meta.py]
    volumes:
      - {ROOT}/deploy/staging-meta.py:/fixture/staging-meta.py:ro,z
      - {directory}/meta.pem:/fixture/meta.pem:ro,z
      - {directory}/meta.key:/fixture/meta.key:ro,z
      - {directory}/voice.ogg:/fixture/voice.ogg:ro,z
      - {directory}/long.ogg:/fixture/long.ogg:ro,z
    networks:
      private:
        aliases: [graph.facebook.com, lookaside.fbsbx.com]
""")
    return env


def event(socket, expected: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if json.loads(socket.recv(timeout=deadline - time.monotonic()))["type"] == expected:
            return
    raise AssertionError(f"WebSocket event missing: {expected}")


def wait_for(probe):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(0.5)
    raise AssertionError("Staging probe did not reach its expected state")


def verify(compose, directory: Path, port: int) -> None:
    started = time.monotonic()
    compose("up", "-d", "--wait", "db")
    compose("run", "--rm", "migrate")
    compose("run", "--rm", "migrate", "python", "-m", "alembic", "check")
    compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
    print(f"Fresh start including database initialization and migration: {time.monotonic() - started:.2f}s",
          flush=True)
    for service in ("api", "db", "asr", "transcription"):
        container = compose("ps", "-q", service, capture=True).decode().strip()
        bindings = run(
            "docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", container,
            capture=True,
        )
        assert not json.loads(bindings), f"Private {service} has published ports"

    def execute(code: str, *args: str) -> str:
        return compose("exec", "-T", "api", "bi3li-entrypoint", "python", "-", *args,
                       stdin=code.encode(), capture=True).decode().strip()

    execute("""
import sys
from app.auth.schemas import AdminCredentials
from app.auth.service import create_admin
from app.db.session import get_session_factory
with get_session_factory()() as db:
    for email in sys.argv[2:]:
        create_admin(db, AdminCredentials(email=email, full_name="Staging Operator", password=sys.argv[1]))
""", PASSWORD, OWNER, OTHER)
    execute("""
import sys
from os import environ
from sqlalchemy import text
from app.core.config import WhatsAppSettings
from app.db.session import get_session_factory
from app.whatsapp.client import WhatsAppCloudClient
from app.whatsapp.service import associate_account, check_connection
settings = WhatsAppSettings()
assert not settings.outbound_enabled and settings.automatic_recipient is None
assert environ["DEEPSEEK_ENABLED"] == "false"
with WhatsAppCloudClient(settings) as client:
    assert check_connection(settings, client) is None
with get_session_factory()() as db:
    associate_account(db, settings, sys.argv[1])
with get_session_factory()() as db:
    assert db.execute(text("SELECT current_user, has_schema_privilege('public', 'CREATE'), "
                           "has_table_privilege('alembic_version', 'UPDATE')")).one() == (
        "bi3li_app", False, False
    )
""", OWNER)
    root_ca = directory / "caddy.pem"
    root_ca.write_bytes(compose("exec", "-T", "web", "cat",
                                "/data/caddy/pki/authorities/local/root.crt", capture=True))
    tls = ssl.create_default_context(cafile=str(root_ca))
    origin = f"https://localhost:{port}"
    headers = {"Origin": origin}

    def sign_in(client: httpx.Client, email: str) -> None:
        login = client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
        assert login.raise_for_status().json()["status"] == "mfa_setup_required"
        assert "Secure" in login.headers["set-cookie"] and "HttpOnly" in login.headers["set-cookie"]
        assert client.post(f"{API}/auth/mfa/setup").raise_for_status().json()["qr_code_base64"]
        code = execute("""
import sys
import pyotp
from cryptography.fernet import Fernet
from sqlalchemy import select
from app.auth.models import MFAFactor, User
from app.auth.security import decrypt_totp_secret
from app.core.config import AuthSettings
from app.db.session import get_session_factory
with get_session_factory()() as db:
    encrypted = db.scalar(select(MFAFactor.encrypted_secret).join(User).where(User.email == sys.argv[1]))
    cipher = Fernet(AuthSettings().mfa_encryption_key.get_secret_value())
    print(pyotp.TOTP(decrypt_totp_secret(encrypted, cipher)).now())
""", email)
        assert client.post(f"{API}/auth/mfa/verify", json={"code": code}).raise_for_status()
        assert client.get(f"{API}/auth/me").raise_for_status().json()["email"] == email

    def socket(client: httpx.Client):
        cookie = client.cookies.get("bi3li_session")
        return connect(
            f"wss://localhost:{port}{API}/ws?probe=private-websocket-query-marker",
            ssl=tls, origin=origin, proxy=None,
            additional_headers={"Cookie": f"bi3li_session={cookie}"},
        )

    def webhook(client: httpx.Client, media_id: str) -> None:
        message = {"id": f"wamid.staging.{media_id}", "from": "12025550100",
                   "timestamp": str(int(time.time())), "type": "audio",
                   "audio": {"id": media_id, "voice": True, "mime_type": "audio/ogg",
                             "caption": "private-synthetic-customer-message"}}
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "123",
            "changes": [{"field": "messages", "value": {
                "metadata": {"display_phone_number": "12025550101", "phone_number_id": "456"},
                "messages": [message],
            }}]}]}).encode()
        path = f"{API}/whatsapp/webhook"
        assert client.post(path, content=body).status_code == 403
        signature = hmac.digest((directory / "meta_app").read_bytes(), body, "sha256").hex()
        assert client.post(path, content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"}).status_code == 200

    with httpx.Client(base_url=origin, verify=tls, headers=headers, trust_env=False) as owner, \
         httpx.Client(base_url=origin, verify=tls, headers=headers, trust_env=False) as other:
        redirect = owner.get(f"http://localhost:{port - 1}/pilotage")
        assert redirect.status_code == 308 and redirect.headers["location"] == f"{origin}/pilotage"
        page = owner.get("/pilotage").raise_for_status()
        assert "text/html" in page.headers["content-type"]
        assert page.headers["referrer-policy"] == "same-origin"
        script = page.text.split('src="/assets/', 1)[1].split('"', 1)[0]
        assert owner.get(f"/assets/{script}").raise_for_status()
        manifest = owner.get("/manifest.webmanifest").raise_for_status().json()
        assert manifest["display"] == "standalone"
        for icon in manifest["icons"]:
            assert owner.get(icon["src"]).raise_for_status().headers["content-type"].startswith("image/")
        worker = owner.get("/sw.js").raise_for_status()
        assert "javascript" in worker.headers["content-type"]
        assert owner.get(f"{API}/unknown").status_code == 404
        assert owner.get(f"{API}/auth/me").status_code == 401
        verify_token = (directory / "meta_verify").read_text()
        redirect = owner.get(f"http://localhost:{port - 1}{API}/whatsapp/webhook", params={
            "hub.verify_token": verify_token,
        })
        assert redirect.status_code == 308 and "?" not in redirect.headers["location"]
        response = owner.get(f"{API}/whatsapp/webhook", params={
            "hub.mode": "subscribe", "hub.verify_token": verify_token, "hub.challenge": "12345",
        })
        assert response.raise_for_status().text == "12345"
        sign_in(owner, OWNER)
        sign_in(other, OTHER)
        print("PASS: TLS, SPA, install assets, route isolation, Meta handshake, and two MFA sessions", flush=True)

        with socket(owner) as ws:
            webhook(owner, "1001")
            event(ws, "message.received")
            event(ws, "transcription.completed")
        conversation = owner.get(f"{API}/conversations").raise_for_status().json()["items"][0]["id"]
        messages = f"{API}/conversations/{conversation}/messages"

        def attachments() -> dict:
            return {attachment["media_id"]: attachment
                    for message in owner.get(messages).raise_for_status().json()["items"]
                    for attachment in message["attachments"]}

        first = attachments()["1001"]
        assert first["transcription"]["status"] == "completed"
        content = f'{API}/conversations/attachments/{first["id"]}/content'
        downloaded = owner.get(content).raise_for_status()
        assert downloaded.content == (directory / "voice.ogg").read_bytes()
        assert "no-store" in downloaded.headers["cache-control"]
        assert other.get(content).status_code == 404
        assert owner.post(messages, json={"content": "Must not dispatch"},
                          headers={"Idempotency-Key": str(uuid4())}).status_code == 503
        items = owner.get(messages).raise_for_status().json()["items"]
        assert len(items) == 1 and items[0]["direction"] == "inbound"
        execute("""
import sys
from pathlib import Path
from uuid import UUID
from app.core.config import MediaSettings
source = MediaSettings().directory / UUID(sys.argv[1]).hex
link = source.with_name(".smoke-hardlink")
link.hardlink_to(source)
assert source.samefile(link)
""", first["id"])
        compose("exec", "-T", "transcription", "python", "-c",
                f"from pathlib import Path; p=Path('/var/lib/bi3li/media'); "
                f"assert (p/'.smoke-hardlink').samefile(p/'{first['id'].replace('-', '')}')")
        print("PASS: authenticated WebSocket, media download, owner isolation, hard link, ASR, send guard",
              flush=True)
        verify_isolation(owner, other, socket, conversation, first["id"], execute)
        print("ASR cgroup peak RAM (bytes) and cumulative CPU (microseconds), before recreate:", flush=True)
        compose("exec", "-T", "asr", "cat", "/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/cpu.stat")

        with socket(owner) as ws:
            sales = f"{API}/conversations/{conversation}/fiche/sales"
            revision = owner.get(f"{API}/conversations/{conversation}/fiche").raise_for_status().json()["revision"]
            entry = {"kind": "task", "action": "follow_up", "title": "Synthetic follow-up",
                     "status": "scheduled", "due_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()}
            owner.post(sales, json={"expected_revision": revision, "entry": entry}).raise_for_status()
            event(ws, "notifications.updated")
        unread = f"{API}/notifications/unread"
        assert owner.get(unread).raise_for_status().json()["unread"] == 1
        assert other.get(unread).raise_for_status().json()["unread"] == 0
        compose("stop", "transcription")
        webhook(owner, "1002")
        wait_for(lambda: attachments().get("1002", {}).get("availability") == "available")
        assert attachments()["1002"]["transcription"]["status"] == "pending"
        compose("stop", "api")
        previous_db_secret = (directory / "db_app").read_text()
        rotated_db_secret = token_hex(32)
        compose(
            "exec", "-T", "db", "psql", "--username", "postgres", "--dbname", "bi3li",
            "--set", "ON_ERROR_STOP=1",
            stdin=f"ALTER ROLE bi3li_app PASSWORD '{rotated_db_secret}';\n".encode(),
        )
        replacement = directory / "db_app.rotating"
        replacement.write_text(rotated_db_secret)
        replacement.chmod(0o444)
        replacement.replace(directory / "db_app")
        pre_restart_logs = compose("logs", "--no-color", capture=True).decode()
        compose("stop")
        started = time.monotonic()
        compose("up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "120")
        print(f"Volume-retaining recreate and healthy: {time.monotonic() - started:.2f}s", flush=True)
        wait_for(lambda: attachments()["1002"]["transcription"]["status"] == "completed")
        assert owner.get(content).raise_for_status().content == downloaded.content
        assert owner.get(f"{API}/auth/me").raise_for_status().json()["email"] == OWNER
        webhook(owner, "1002")
        assert len(owner.get(messages).raise_for_status().json()["items"]) == 2
        assert owner.get(unread).raise_for_status().json()["unread"] == 1
        with socket(owner):
            pass
        print("PASS: in-app notification, durable ASR backlog, session/media persistence, replay deduplication",
              flush=True)
        print("PASS: staged database application credential rotation", flush=True)
        verify_limits(owner, other, socket, webhook, attachments, wait_for, execute, compose)
        verify_erasure(owner, webhook, conversation, compose)
        logs = pre_restart_logs + compose("logs", "--no-color", capture=True).decode()
        for secret in (verify_token, (directory / "meta_access").read_text(),
                       (directory / "meta_app").read_text(), PASSWORD, "12025550100",
                       first["transcription"]["transcription_text"], "secret-validation-marker",
                       "private-synthetic-customer-message", "private-websocket-query-marker",
                       previous_db_secret, rotated_db_secret):
            assert secret and secret not in logs
        print("PASS: operational logs omit synthetic secrets, number and transcript", flush=True)

    compose("ps")
    ids = compose("ps", "-q", capture=True).decode().split()
    run("docker", "stats", "--no-stream", *ids)
    compose("exec", "-T", "db", "du", "-sh", "/var/lib/postgresql/18/docker")
    compose("exec", "-T", "api", "du", "-sh", "/var/lib/bi3li/media")
    compose("exec", "-T", "asr", "du", "-sh", "/models")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", required=True, type=Path, help="Local public/synthetic speech WAV")
    parser.add_argument("--models", default=ROOT / ".local/deploy-models", type=Path)
    parser.add_argument("--release", default="v1-rc-final")
    parser.add_argument("--port", default=18443, type=int)
    parser.add_argument("--proxy-subnet", default=IPv4Network("10.203.82.0/28"), type=IPv4Network)
    args = parser.parse_args()
    if args.proxy_subnet.num_addresses < 8:
        parser.error("the proxy subnet must have at least eight addresses")
    context = os.environ.get("DOCKER_CONTEXT")
    endpoint = None if context else os.environ.get("DOCKER_HOST")
    if not endpoint:
        endpoint = run(
            "docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}",
            *([context] if context else []), capture=True,
        ).decode().strip()
    if not endpoint.startswith("unix://"):
        parser.error("the smoke test requires a local Unix-socket Docker engine")
    # Ignore inherited Compose/project settings so verification cannot target a deployed stack.
    for key in tuple(os.environ):
        if key.startswith(("BI3LI_", "META_", "COMPOSE_")):
            del os.environ[key]
    project = f"bi3li-smoke-{token_hex(4)}"
    with TemporaryDirectory(prefix=f"{project}-") as work:
        directory = Path(work)
        env = provision(
            directory, args.sample, args.release, args.models.resolve(), args.port, args.proxy_subnet
        )
        command = ("docker", "compose", "-p", project, "--env-file", str(env),
                   "-f", "compose.yaml", "-f", str(directory / "mock.yaml"))

        def compose(*args: str, **kwargs) -> bytes:
            return run(*command, *args, **kwargs)

        try:
            verify(compose, directory, args.port)
        except Exception:
            compose("logs", "--tail", "35")
            raise
        finally:
            compose("down")
            print(f"Stopped isolated staging project {project}; synthetic named volumes retained.",
                  flush=True)


if __name__ == "__main__":
    main()
