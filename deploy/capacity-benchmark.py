"""Benchmark the existing staging stack using only synthetic customer traffic."""

import argparse
import hmac
import json
import os
import ssl
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from ipaddress import IPv4Network
from pathlib import Path
from secrets import token_hex
from statistics import median
from tempfile import TemporaryDirectory
from threading import Event

import httpx
from capacity_fixture import (
    MEMORY,
    build_assets,
    cgroups,
    counters,
    encode,
    fixture,
    load_fixture,
)
from staging_smoke_support import API, LocalStack
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

OWNER = "capacity@example.com"
POLL = """
SELECT coalesce(json_agg(q), '[]'::json) FROM (
    SELECT m.id, m.whatsapp_message_id AS external_id, m.conversation_id, a.id AS asset_id, a.media_id,
           a.download_attempts, a.download_after, a.storage_path, a.file_size, t.status,
           t.retry_count, t.error_message,
           extract(epoch FROM m.created_at)::float AS arrived,
           extract(epoch FROM t.created_at)::float AS queued,
           extract(epoch FROM t.updated_at)::float AS updated, t.processing_duration,
           t.transcription_text AS transcript, t.detected_language AS language
    FROM messages m LEFT JOIN message_attachments a ON a.message_id=m.id
    LEFT JOIN message_transcriptions t ON t.attachment_id=a.id
    WHERE m.whatsapp_message_id LIKE 'wamid.cap.%s.%%'
) q
"""


def setup(stack: LocalStack) -> str:
    stack.recovery("prepare")
    stack.compose("up", "-d", "--no-build", "--wait", "db")
    stack.compose("run", "--rm", "--no-deps", "migrate")
    stack.start()
    password = token_hex(24)
    stack.python("""
import sys
from os import environ
from app.auth.schemas import AdminCredentials
from app.auth.service import create_admin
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
    create_admin(db, AdminCredentials(email=sys.argv[1], full_name="Capacity operator", password=sys.argv[2]))
with get_session_factory()() as db:
    associate_account(db, settings, sys.argv[1])
""", OWNER, password)
    return password


def distribution(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {"n": len(values), "p50": round(median(values), 4),
            "p95": round(ordered[(95 * len(values) - 1) // 100], 4), "max": round(ordered[-1], 4)}


class Traffic:
    def __init__(self, stack: LocalStack, owner: httpx.Client) -> None:
        self.stack = stack
        self.origin = f"https://localhost:{stack.port}"
        certificate = stack.compose("exec", "-T", "web", "cat",
                                    "/data/caddy/pki/authorities/local/root.crt", capture=True)
        self.tls = ssl.create_default_context(cadata=certificate)
        self.key = (stack.directory / "meta_app").read_bytes()
        self.cookie = owner.cookies.get("bi3li_session")

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.origin, verify=self.tls, trust_env=False, timeout=4,
                            headers={"Origin": self.origin}, cookies={"bi3li_session": self.cookie})

    def inbound(self, client: httpx.Client, case: str, number: int, media_id: str | None = None):
        id_ = f"wamid.cap.{case}.{number}"
        message = {"id": id_, "from": str(12025550100 + number % 60), "timestamp": str(int(time.time()))}
        if media_id is None:
            message.update(type="text", text={"body": "Bonjour, est-ce que ce produit est disponible ?"})
        else:
            kind = "image" if media_id.startswith("3") else "audio"
            message.update(type=kind)
            message[kind] = {"id": media_id, "mime_type": "image/png" if kind == "image" else "audio/ogg"}
            if kind == "audio":
                message[kind]["voice"] = True
        metadata = {"display_phone_number": "12025550101", "phone_number_id": "456"}
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "123", "changes": [
            {"field": "messages", "value": {"metadata": metadata, "messages": [message]}},
        ]}]}).encode()
        signature = hmac.digest(self.key, body, "sha256").hex()
        sent_at = time.time()
        response = client.post(f"{API}/whatsapp/webhook", content=body,
                               headers={"X-Hub-Signature-256": f"sha256={signature}"})
        return id_, sent_at, response.status_code, time.time() - sent_at

    def receive(self, stop: Event, ready: Event, seen: dict, errors: Counter) -> None:
        while not stop.is_set():
            try:
                with connect(f"wss://localhost:{self.stack.port}{API}/ws", ssl=self.tls, proxy=None,
                             origin=self.origin, additional_headers={"Cookie": f"bi3li_session={self.cookie}"},
                             open_timeout=3, close_timeout=1) as socket:
                    ready.set()
                    while not stop.is_set():
                        try:
                            event = json.loads(socket.recv(timeout=0.5))
                        except TimeoutError:
                            continue
                        if event["type"] == "message.received":
                            emitted = datetime.fromisoformat(event["timestamp"]).timestamp()
                            seen[event["data"]["message_id"]] = (time.time(), emitted)
            except (OSError, TimeoutError, WebSocketException) as exc:
                errors[type(exc).__name__] += 1
                stop.wait(0.5)


def read_rows(stack: LocalStack, case: str) -> list[dict]:
    assert case.isascii() and case.isalnum()
    return json.loads(stack.sql(POLL % case))


def until(probe, *, timeout: float = 150):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(0.4)
    raise TimeoutError("Capacity probe did not reach its expected state")


def media_path(asset: str) -> str:
    return f"{API}/conversations/attachments/{asset}/content"


def salesperson(traffic: Traffic, stop: Event, anchor: dict, delay: float) -> tuple[dict, dict]:
    timings = defaultdict(list)
    codes = defaultdict(Counter)
    conversation = f"{API}/conversations/{anchor['conversation_id']}"
    paths = {
        "inbox": f"{API}/conversations",
        "history": f"{conversation}/messages",
        "fiche": f"{conversation}/fiche",
        "pilotage": f"{API}/commercial/summary",
        "audio": media_path(anchor["asset_id"]),
        "image": media_path(anchor["image_id"]),
    }
    with traffic.client() as browser:
        stop.wait(delay)
        while not stop.is_set():
            for label, path in paths.items():
                started = time.monotonic()
                try:
                    response = browser.get(path)
                    codes[label][str(response.status_code)] += 1
                    if response.is_success:
                        timings[label].append(time.monotonic() - started)
                except httpx.TransportError as exc:
                    codes[label][type(exc).__name__] += 1
            stop.wait(5)
    return timings, codes


def monitor(paths: dict, stop: Event) -> dict:
    samples = {name: [counters(path)] for name, path in paths.items()}
    while not stop.wait(0.4):
        for name, path in paths.items():
            if path.exists():
                samples[name].append(counters(path))
    result = {}
    for name, values in samples.items():
        result[name] = {"samples": len(values)}
        for key in ("cpu_us", "io_bytes", "oom_kill", "throttled_us"):
            result[name][key] = values[-1][key] - values[0][key]
        for key in ("memory_bytes", "working_bytes"):
            result[name][f"peak_{key}"] = max(value[key] for value in values)
    return result


def schedule(size: int) -> list[str | None]:
    # Exact 70/20/10 mix. Three waves, with 60% of the volume in the middle wave.
    voice = ("2000", "2001", "2000", "2002", "2001")
    return [voice[i // 10 % len(voice)] if i % 10 in (1, 6) else
            str(3000 + i // 10 % 2) if i % 10 == 4 else None for i in range(size)]


def queue_high_water(completed: list[dict]) -> int:
    edges = []
    for row in completed:
        claimed = row["updated"] - row["processing_duration"]
        if claimed > row["queued"]:
            edges.extend(((row["queued"], 1), (claimed, -1)))
    depth = peak = 0
    for _, change in sorted(edges):
        depth += change
        peak = max(peak, depth)
    return peak


def stored_media_stats(stack: LocalStack, media: list[dict]) -> dict:
    arrived = {row["storage_path"]: row["arrived"] for row in media if row["storage_path"]}
    if not arrived:
        return {"n": 0}
    modified = json.loads(stack.python("""
import json
import sys
from pathlib import Path
root = Path("/var/lib/bi3li/media")
print(json.dumps({name: (root / name).stat().st_mtime for name in json.loads(sys.argv[1])}))
""", json.dumps(list(arrived))))
    return {
        "arrival_to_file_s_estimated": distribution([
            max(0, modified[name] - timestamp) for name, timestamp in arrived.items()
        ]),
        "stored_per_minute": round(60 * len(arrived) / max(1, max(modified.values()) - min(arrived.values())), 2),
    }


def day(traffic: Traffic, size: int, anchor: dict, durations: dict, *, spacing: float) -> dict:
    stack = traffic.stack
    case = str(size)
    stop, ready = Event(), Event()
    seen, ws_errors = {}, Counter()
    submitted, latencies, statuses = {}, [], Counter()
    started = time.time()
    conn = cgroups(stack)
    with ThreadPoolExecutor(max_workers=12) as pool, traffic.client() as sender:
        ws = pool.submit(traffic.receive, stop, ready, seen, ws_errors)
        observers = [pool.submit(salesperson, traffic, stop, anchor, offset) for offset in (0, 0.5, 1)]
        resources = pool.submit(monitor, conn, stop)
        try:
            if not ready.wait(10):
                raise TimeoutError("WebSocket did not connect")
            workload = schedule(size)
            for i in range(0, size, 5):
                if i in (size // 5, 4 * size // 5):
                    time.sleep(4)
                pending = [pool.submit(traffic.inbound, sender, case, j, workload[j])
                           for j in range(i, i + 5)]
                for request in pending:
                    try:
                        id_, at, status, elapsed = request.result()
                    except httpx.TransportError as exc:
                        statuses[type(exc).__name__] += 1
                        continue
                    statuses[str(status)] += 1
                    if status == 200:
                        submitted[id_] = at
                        latencies.append(elapsed)
                time.sleep(spacing)
            end_intake = time.time()

            def drained():
                rows = read_rows(stack, case)
                return rows if len(rows) == len(submitted) and all(
                    (not row["media_id"] or row["storage_path"] or row["download_after"] is None)
                    and (not row["storage_path"] or row["media_id"].startswith("3")
                         or row["status"] in ("completed", "failed"))
                    for row in rows
                ) else None

            rows = until(drained, timeout=720)
            ended = time.time()
        finally:
            stop.set()
        timings, codes = defaultdict(list), defaultdict(Counter)
        for observer in observers:
            durations_by_path, counts = observer.result()
            for label, values in durations_by_path.items():
                timings[label].extend(values)
            for label, outcomes in counts.items():
                codes[label].update(outcomes)
        ws.result()
        usage = resources.result()
    assert {row["external_id"] for row in rows} == submitted.keys()
    completed = [row for row in rows if row["status"] == "completed"]
    media = [row for row in rows if row["media_id"]]
    ws_rows = [row for row in rows if row["id"] in seen]
    return {
        "volume": size, "wall_s": round(ended - started, 2), "intake_s": round(end_intake - started, 2),
        "drain_after_intake_s": round(ended - end_intake, 2), "intake_http": statuses, "durable": len(rows),
        "intake_s_latency": distribution(latencies),
        "sales_s_latency": {key: distribution(values) for key, values in timings.items()},
        "sales_http": codes, "websocket_missing": len(rows) - len(ws_rows), "websocket_errors": ws_errors,
        "ws_from_submit_s": distribution([seen[r["id"]][0] - submitted[r["external_id"]] for r in ws_rows]),
        "ws_transport_s": distribution([seen[r["id"]][0] - seen[r["id"]][1] for r in ws_rows]),
        "media_expected": len(media), "media_stored": sum(bool(r["storage_path"]) for r in media),
        "media_bytes": sum(r["file_size"] or 0 for r in media if r["storage_path"]),
        "media_worker": stored_media_stats(stack, media),
        "voice_completed": len(completed), "voice_failed": sum(r["status"] == "failed" for r in rows),
        "voice_retries": sum(r["retry_count"] or 0 for r in rows),
        "voice_completed_per_minute": round(
            60 * len(completed) / max(1, max(r["updated"] for r in completed) - min(r["queued"] for r in completed)),
            2,
        ) if completed else 0,
        "voice_errors": Counter(r["error_message"] for r in rows if r["error_message"]),
        "voice_processing_s": distribution([r["processing_duration"] for r in completed]),
        "voice_queue_s_estimated": distribution([
            max(0, r["updated"] - r["queued"] - r["processing_duration"]) for r in completed
        ]),
        "voice_peak_pending_estimated": queue_high_water(completed),
        "voice_e2e_s": distribution([r["updated"] - r["arrived"] for r in completed]),
        "voice_realtime_factor": distribution([r["processing_duration"] / durations[r["media_id"]] for r in completed]),
        "resources": usage, "spacing_s": spacing,
    }


def normalize(text: str) -> str:
    chars = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(
        char if char.isalnum() else " " if not unicodedata.combining(char) else ""
        for char in chars if char != "ـ"
    ).split())


def edit_distance(reference, hypothesis) -> int:
    previous = list(range(len(hypothesis) + 1))
    for index, expected in enumerate(reference, start=1):
        current = [index]
        for j, actual in enumerate(hypothesis, start=1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (expected != actual)))
        previous = current
    return previous[-1]


def quality(traffic: Traffic, manifest: Path, assets: Path) -> dict:
    records = json.loads(manifest.read_text())
    clips = [encode(manifest.parent / item["file"], assets / f"{4000+i}.ogg")
             for i, item in enumerate(records)]
    stop = Event()
    with ThreadPoolExecutor(max_workers=2) as pool, traffic.client() as client:
        resource_probe = pool.submit(monitor, cgroups(traffic.stack), stop)
        try:
            for i in range(len(records)):
                assert traffic.inbound(client, "quality", i, str(4000 + i))[2] == 200

            def finished():
                rows = read_rows(traffic.stack, "quality")
                return rows if len(rows) == len(records) and all(
                    row["status"] in ("completed", "failed") for row in rows
                ) else None

            rows = until(finished, timeout=360)
        finally:
            stop.set()
        resources = resource_probe.result()
    results = defaultdict(list)
    for row in rows:
        index = int(row["media_id"]) - 4000
        item = records[index]
        reference, hypothesis = normalize(item["reference"]), normalize(row["transcript"] or "")
        words, recognized = reference.split(), hypothesis.split()
        results[item["group"]].append({
            "id": item["source_id"], "revision": item["revision"], "duration_s": clips[index],
            "reference": item["reference"], "hypothesis": row["transcript"], "status": row["status"],
            "reported_language": row["language"], "processing_s": row["processing_duration"],
            "retry_count": row["retry_count"], "words": len(words), "word_edits": edit_distance(words, recognized),
            "chars": len(reference.replace(" ", "")),
            "char_edits": edit_distance(reference.replace(" ", ""), hypothesis.replace(" ", "")),
        })
    return {"groups": {name: {
        "clips": items, "wer": sum(i["word_edits"] for i in items) / sum(i["words"] for i in items),
        "cer": sum(i["char_edits"] for i in items) / sum(i["chars"] for i in items),
        "rtf": distribution([i["processing_s"] / i["duration_s"] for i in items if i["processing_s"] is not None]),
    } for name, items in results.items()}, "resources": resources}


def download(traffic: Traffic, client: httpx.Client, row: dict) -> bytes:
    response = client.get(media_path(row["asset_id"])).raise_for_status()
    body = response.content
    assert body == (traffic.stack.directory / "capacity-media" / f"{row['media_id']}.ogg").read_bytes()
    ranged = client.get(media_path(row["asset_id"]), headers={"Range": "bytes=0-1023"})
    assert ranged.status_code == 206 and ranged.content == body[:1024]
    return body


def outage(traffic: Traffic, anchor: dict, memory_mib: int) -> dict:
    stack = traffic.stack
    asr_id = stack.compose("ps", "-q", "asr", capture=True)
    worker_id = stack.compose("ps", "-q", "transcription", capture=True)
    stack.compose("stop", "transcription")
    with traffic.client() as client, ThreadPoolExecutor(max_workers=6) as pool:
        media = ["2002", "3001", "2001", "3000"] * 4
        for item in [pool.submit(traffic.inbound, client, "overload", i, m) for i, m in enumerate(media)]:
            assert item.result()[2] == 200

        def media_ready():
            rows = read_rows(stack, "overload")
            return rows if len(rows) == len(media) and all(row["storage_path"] for row in rows) else None

        rows = until(media_ready)
        voices = [row for row in rows if row["status"] == "pending"]
        assert len(voices) == 8
        played = sum(len(download(traffic, client, row)) for row in voices)

        # Lower just the disposable ASR container to force actual memory pressure during inference.
        fault_at = time.time()
        try:
            stack.run("docker", "update", "--memory", "128m", "--memory-swap", "128m", asr_id, capture=True)
            fault_future = pool.submit(
                client.post, f"{API}/transcription/attachments/{anchor['asset_id']}", timeout=8,
            )
            assert traffic.inbound(client, "fault", 0)[2] == 200
            download(traffic, client, voices[0])
            try:
                fault_http = fault_future.result().status_code
            except httpx.TransportError as exc:
                fault_http = type(exc).__name__
        finally:
            limit = f"{memory_mib}m"
            stack.run("docker", "update", "--memory", limit, "--memory-swap", limit, asr_id, capture=True)
        until(lambda: stack.run("docker", "inspect", "-f", "{{.State.Health.Status}}", asr_id,
                                capture=True) == "healthy")
        oom = stack.run("docker", "events", "--since", str(fault_at), "--until", str(time.time()),
                        "--filter", f"container={asr_id}", "--filter", "event=oom", capture=True)

        # An automatic inference holds the real file-lock while the real provider is paused.
        stack.run("docker", "pause", asr_id, capture=True)
        try:
            stack.run("docker", "start", worker_id, capture=True)
            claim = until(lambda: next((r for r in read_rows(stack, "overload") if r["status"] == "processing"), None))
            until(lambda: stack.python("""
from pathlib import Path
import fcntl
try:
    with (Path("/var/lib/bi3li/media") / ".asr-slot-0").open("r") as slot:
        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("held")
except FileNotFoundError:
    pass
""") == "held", timeout=10)
            rejection = client.post(f"{API}/transcription/attachments/{anchor['asset_id']}")
            assert rejection.status_code == 429 and rejection.headers["Retry-After"] == "2"
            assert rejection.json()["detail"] == "Transcription capacity reached."
            download(traffic, client, claim)
            killed_at = time.time()
            stack.run("docker", "kill", "--signal", "KILL", worker_id, capture=True)
        finally:
            stack.run("docker", "unpause", asr_id, capture=True)
        stack.run("docker", "start", worker_id, capture=True)
        manual = client.post(f"{API}/transcription/attachments/{anchor['asset_id']}", timeout=60)
        assert manual.status_code in (200, 429)
        thread_path = f"{API}/conversations/{anchor['conversation_id']}"
        version = client.get(thread_path).raise_for_status().json()["read_version"]
        client.post(f"{thread_path}/read", json={"read_version": version}).raise_for_status()

        def recovered():
            state = read_rows(stack, "overload")
            return state if sum(r["status"] in ("failed", "completed") for r in state) == 8 else None

        recovered_rows = until(recovered, timeout=440)
        interrupted = next(r for r in recovered_rows if r["id"] == claim["id"])
        assert interrupted["status"] == "completed" and interrupted["retry_count"] == 1
        assert sum(r["status"] == "completed" for r in recovered_rows) == 8
        assert len(read_rows(stack, "fault")) == 1
    return {"attachments_played_while_queued": len(voices), "queued_audio_bytes": played,
            "memory_fault_limit_mib": 128, "asr_oom_events": len(oom.splitlines()), "fault_manual_http": fault_http,
            "manual_while_automatic_http": rejection.status_code, "manual_after_restart_http": manual.status_code,
            "automatic_completed_after_restart": 8, "killed_job_recovery_s": interrupted["updated"] - killed_at}


def backup_under_traffic(traffic: Traffic, anchor: dict) -> dict:
    stack = traffic.stack
    stop, ready = Event(), Event()
    seen, errors = {}, Counter()
    first_attempts, retry_attempts = Counter(), Counter()
    misses = []
    began = time.time()
    with ThreadPoolExecutor(max_workers=4) as pool, traffic.client() as client:
        ws = pool.submit(traffic.receive, stop, ready, seen, errors)
        sales = pool.submit(salesperson, traffic, stop, anchor, 0)
        try:
            assert ready.wait(10)
            backup = pool.submit(stack.recovery, "backup")
            index = 0
            while not backup.done() or index < 10:
                try:
                    code = str(traffic.inbound(client, "backup", index)[2])
                except httpx.TransportError as exc:
                    code = type(exc).__name__
                first_attempts[code] += 1
                if code != "200":
                    misses.append(index)
                index += 1
                time.sleep(0.5)
            backup.result()
            completed = time.time()
            for i in misses:
                assert traffic.inbound(client, "backup", i)[2] == 200
                retry_attempts["200"] += 1
            rows = read_rows(stack, "backup")
            assert len(rows) == index
            assert traffic.inbound(client, "backup", 0)[2] == 200
            assert len(read_rows(stack, "backup")) == index
            download(traffic, client, anchor)
        finally:
            stop.set()
        _, sales_codes = sales.result()
        ws.result()
    size = sum(file.stat().st_size for file in stack.repo.rglob("*.gpg"))
    return {"total_s": completed - began, "first_attempt": first_attempts, "retries": retry_attempts,
            "durable": len(rows), "sales_http": sales_codes, "ws_disconnects": errors,
            "encrypted_files_bytes_including_wal": size}


def run(args) -> None:
    with TemporaryDirectory(prefix="bi3li-capacity-", ignore_cleanup_errors=True) as temp:
        stack = fixture(Path(temp), args.sample, args.cpus, args.port, args.concurrency, args.proxy_subnet)
        assets = stack.directory / "capacity-media"
        durations = build_assets(assets, args.sample)
        try:
            password = setup(stack)
            with stack.client() as owner:
                load_fixture("recovery-drill.py").enroll(stack, owner, OWNER, password)
                traffic = Traffic(stack, owner)
                traffic.inbound(owner, "warm", 0, "2002")
                traffic.inbound(owner, "warm", 1, "3001")
                anchor = until(lambda: next((row for row in read_rows(stack, "warm")
                                            if row["status"] == "completed"), None))
                anchor["image_id"] = until(lambda: next(
                    (row["asset_id"] for row in read_rows(stack, "warm")
                     if row["media_id"] == "3001" and row["storage_path"]), None,
                ))
                result = {
                    "project": stack.env["COMPOSE_PROJECT_NAME"], "cpuset": args.cpus,
                    "concurrency": args.concurrency, "clip_s": durations, "cases": [],
                    "started_at": datetime.now(UTC).isoformat(),
                }
                for size in args.volumes:
                    result["cases"].append(day(traffic, size, anchor, durations, spacing=args.spacing))
                    args.output.write_text(json.dumps(result, indent=2) + "\n")
                    print(f"Finished {size} inbound on CPUs {args.cpus}", flush=True)
                if args.paced_peak:
                    result["paced_peak"] = day(traffic, 60, anchor, durations, spacing=10)
                    args.output.write_text(json.dumps(result, indent=2) + "\n")
                    print(f"Finished paced peak on CPUs {args.cpus}", flush=True)
                if args.quality:
                    result["quality"] = quality(traffic, args.quality, assets)
                    args.output.write_text(json.dumps(result, indent=2) + "\n")
                    print("Finished independent speech evaluation", flush=True)
                if args.recovery:
                    result["outage"] = outage(traffic, anchor, MEMORY[len(args.cpus.split(","))][3])
                    args.output.write_text(json.dumps(result, indent=2) + "\n")
                    print("Finished ASR exhaustion and worker restart verification", flush=True)
                    result["backup"] = backup_under_traffic(traffic, anchor)
                    args.output.write_text(json.dumps(result, indent=2) + "\n")
                    print("Finished backup under traffic", flush=True)
                result["disk"] = {
                    "database_bytes": int(stack.sql("SELECT pg_database_size(current_database())")),
                    "media_du_kib": int(stack.compose("exec", "-T", "api", "du", "-sk", "/var/lib/bi3li/media",
                                                     capture=True).split()[0]),
                    "wal_generated_bytes": int(stack.sql("SELECT wal_bytes FROM pg_stat_wal")),
                }
                args.output.write_text(json.dumps(result, indent=2) + "\n")
        finally:
            stack.compose("stop", "db")
            if (stack.repo / "wal").exists():
                stack.compose("run", "--rm", "--no-deps", "-T", "--user", "root", "--entrypoint", "chown",
                              "db", f"{os.getuid()}:{os.getgid()}", "/backup/wal")
            stack.compose("down")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpus", required=True, help="Comma-separated list of 2, 4 or 8 distinct logical CPUs.")
    parser.add_argument("--port", type=int, default=24443)
    parser.add_argument("--proxy-subnet", type=IPv4Network, default=IPv4Network("10.203.92.0/28"))
    parser.add_argument("--concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--volumes", type=int, nargs="*", choices=(60, 100, 300, 600), default=(100, 300, 600))
    parser.add_argument("--spacing", type=float, default=1)
    parser.add_argument("--paced-peak", action="store_true", help="Add a paced 60-message peak to this run.")
    parser.add_argument("--quality", type=Path, help="Manifest generated by capacity-quality.py.")
    parser.add_argument("--recovery", action="store_true", help="Test ASR exhaustion, worker crash and live backup.")
    arguments = parser.parse_args()
    cpus = arguments.cpus.split(",")
    if len(cpus) not in (2, 4, 8) or len(set(cpus)) != len(cpus) or not all(cpu.isdecimal() for cpu in cpus):
        parser.error("--cpus needs 2, 4 or 8 distinct logical CPU IDs")
    if arguments.spacing < 0 or arguments.output.exists():
        parser.error("Use nonnegative spacing and a new output path")
    if arguments.recovery and arguments.concurrency != 1:
        parser.error("The shared-slot recovery scenario expects --concurrency 1")
    if arguments.paced_peak and 60 in arguments.volumes:
        parser.error("Use either --paced-peak or --volumes 60 for the 60-message case")
    run(arguments)
