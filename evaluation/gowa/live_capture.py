"""Local event and resource capture for the single-account GoWA lab."""

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import math
import os
import re
import statistics
import subprocess
import threading
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".live"
TRACE = LOCAL / "trace.jsonl"
CONTACTS = LOCAL / "contacts.txt"
API = "http://127.0.0.1:30126"
SLOT = "eval-a"
NETWORK = "bi3li-gowa-eval_default"
SERVICES = ("gowa", "postgres")
EVENTS = (
    "message", "message.ack", "device.paired", "device.connected",
    "device.disconnected", "device.logged_out", "device.temporary_ban",
    "device.reachout_timelock",
)
TOKEN = re.compile(r"\bm1262-[a-z0-9-]{1,32}\b", re.IGNORECASE)
PERSON = re.compile(r"[0-9]{7,20}(?:@s\.whatsapp\.net|@lid)?")
LOCK = threading.Lock()


def clock():
    return {"utc_ns": time.time_ns(), "monotonic_ns": time.monotonic_ns()}


def settings():
    return dict(line.split("=", 1) for line in (ROOT / ".env").read_text().splitlines()
                if line and not line.startswith("#"))


def authorization():
    credentials = f"gowa-admin:{settings()['GOWA_ADMIN_PASSWORD']}".encode()
    return "Basic " + base64.b64encode(credentials).decode()


def api(path, *, data=None):
    headers = {"Authorization": authorization(), "Content-Type": "application/json"}
    body = json.dumps(data).encode() if data is not None else None
    request = Request(API + path, headers=headers, data=body, method="PATCH" if body else "GET")
    with urlopen(request, timeout=5) as response:
        return json.load(response)["results"]


def record(kind, *, at=None, durable=False, **fields):
    entry = json.dumps({"kind": kind, **(at or clock()), **fields})
    with LOCK, TRACE.open("a", encoding="utf-8") as trace:
        trace.write(entry + "\n")
        if durable:
            trace.flush()
            os.fsync(trace.fileno())


def capture(channel, event, at, **transport):
    name = event.get("event")
    if name not in EVENTS or event.get("device_id") != SLOT:
        return
    if name.startswith("device."):
        record(channel, at=at, event=name, provider_time=event.get("timestamp"), **transport)
        return
    payload = event.get("payload", {})
    allowed = set(CONTACTS.read_text().splitlines()) if CONTACTS.exists() else set()
    chat = next((payload.get(key) for key in ("chat_id", "chat_lid")
                 if payload.get(key) in allowed), None)
    if chat is None:
        return
    token = TOKEN.search(payload.get("body") or "")
    meta = payload.get("media_info") or {}
    media = next((kind for kind in ("image", "audio", "video", "document")
                  if kind in payload), None)
    if not isinstance(meta, dict):
        meta = {}
    ids = payload.get("ids") if name == "message.ack" else [payload.get("id")]
    for message_id in ids or ():
        if not isinstance(message_id, str) or not message_id:
            continue
        record(channel, at=at, durable=channel == "webhook", event=name, message_id=message_id,
               receipt=payload.get("receipt_type"), provider_time=event.get("timestamp"),
               token=token.group().lower() if token else None, reply_to=payload.get("replied_to_id"),
               outgoing=payload.get("is_from_me"), source=payload.get("source"), media=media,
               media_meta={key: meta[key] for key in (
                   "mime_type", "file_length", "file_sha256", "width", "height", "seconds", "ptt"
               ) if key in meta},
               **transport)


def verified(headers, body, secret, now):
    timestamp = headers.get("X-Webhook-Timestamp", "")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp) or abs(now - int(timestamp)) > 120:
        return False
    return all(hmac.compare_digest(headers.get(name, ""), "sha256=" + hmac.new(
        secret, message, hashlib.sha256
    ).hexdigest()) for name, message in (
        ("X-Hub-Signature-256", body),
        ("X-Webhook-Signature-256", timestamp.encode() + b"." + body),
    ))


def receiver(secret, source):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            at = clock()
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.client_address[0] != source or self.path != "/gowa" or not 0 < size <= 1_048_576:
                    self.finish_request(403)
                    return
                body = self.rfile.read(size)
                if not verified(self.headers, body, secret, at["utc_ns"] / 1e9):
                    self.finish_request(401)
                    return
                event = json.loads(body)
                if event == {"event": "gowa.test", "device_id": "synthetic", "payload": {"test": True}}:
                    record("diagnostic", at=at)
                else:
                    capture("webhook", event, at, request_id=self.headers.get("X-Webhook-Request-Id"),
                            attempt=self.headers.get("X-Webhook-Attempt"))
                self.finish_request(204)
            except (ValueError, AttributeError, TypeError):
                self.finish_request(400)

        def finish_request(self, status):
            self.send_response(status)
            self.end_headers()

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *_):
            return
    return Handler


def websocket():
    url = "ws://127.0.0.1:30126/ws?device_id=" + SLOT + "&events=" + ",".join(EVENTS)
    while True:
        try:
            with connect(url, additional_headers={"Authorization": authorization()},
                         open_timeout=3) as socket:
                record("websocket_up")
                for message in socket:
                    at = clock()
                    frame = json.loads(message)
                    if frame.get("code") == "WEBHOOK_EVENT":
                        capture("websocket", frame["result"], at)
                    elif frame.get("code") in {"LOGIN_SUCCESS", "DEVICE_LOGGED_OUT", "DEVICE_STREAM_REPLACED"}:
                        record("websocket_control", at=at, event=frame["code"])
        except (OSError, WebSocketException, ValueError):
            pass
        record("websocket_down")
        time.sleep(1)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=5).strip()


def service_pid(service):
    return docker("inspect", "-f", "{{.State.Pid}}", f"{NETWORK.removesuffix('_default')}-{service}-1")


def resources():
    def values(path):
        return {key: int(value) for key, value in (line.split() for line in path.read_text().splitlines())}

    while True:
        for service in SERVICES:
            try:
                pid = service_pid(service)
                proc = Path(f"/proc/{pid}")
                if pid == "0":
                    continue
                relative = (proc / "cgroup").read_text().strip().split(":", 2)[2]
                group = Path("/sys/fs/cgroup") / relative.lstrip("/")
                mem = int((group / "memory.current").read_text())
                traffic = next(line for line in (proc / "net/dev").read_text().splitlines() if "eth0:" in line)
                counters = traffic.split(":", 1)[1].split()
                record("resource", service=service, pid=pid, cpu_us=values(group / "cpu.stat")["usage_usec"],
                       working_set=mem - values(group / "memory.stat")["inactive_file"],
                       rx_bytes=int(counters[0]), tx_bytes=int(counters[8]))
            except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
                record("resource_gap", service=service)
        time.sleep(1)


def monitor():
    secret = settings()["GOWA_WEBHOOK_SECRET"].encode()
    gateway = docker("network", "inspect", NETWORK, "-f", "{{(index .IPAM.Config 0).Gateway}}")
    source = docker("inspect", "bi3li-gowa-eval-gowa-1", "-f",
                    '{{(index .NetworkSettings.Networks "bi3li-gowa-eval_default").IPAddress}}')
    with ThreadingHTTPServer((gateway, 30127), receiver(secret, source)) as http:
        for task in (http.serve_forever, websocket, resources):
            threading.Thread(target=task, daemon=True).start()
        config = api(f"/devices/{SLOT}/webhook")
        target = f"http://{gateway}:30127/gowa"
        if config.get("webhook_url") not in (None, "", target):
            raise SystemExit("The test slot already has a different webhook destination.")
        api(f"/devices/{SLOT}/webhook", data={
            "webhook_url": target, "webhook_secret": secret.decode(),
            "webhook_events": ",".join(EVENTS), "webhook_insecure_skip_verify": False,
        })
        record("monitor_up")
        print("Capture ready: signed webhook and authenticated WebSocket for eval-a.", flush=True)
        threading.Event().wait()


def allow():
    identity = getpass.getpass("Authorized recipient number with country code (or known JID): ").strip().lstrip("+")
    if not PERSON.fullmatch(identity):
        raise SystemExit("Enter an international number or a full personal WhatsApp JID.")
    if "@" not in identity:
        identity += "@s.whatsapp.net"
    with CONTACTS.open("a", encoding="utf-8") as file:
        file.write(identity + "\n")
    print("Authorized recipient added locally.")


def mark(label, observed_utc=None):
    at = clock()
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,40}", label):
        raise SystemExit("Use a short label containing letters, digits, or hyphens.")
    if observed_utc is None:
        record("mark", at=at, label=label)
    else:
        observed = datetime.fromisoformat(observed_utc)
        if observed.utcoffset() is None:
            raise SystemExit("Use an ISO 8601 timestamp with a UTC offset.")
        if not label.startswith("sent-"):
            raise SystemExit("Use an external timestamp only for a sent-* token marker.")
        record("phone_send", at=at, label=label.lower(), observed_utc_ns=int(observed.timestamp() * 1e9))
    print(datetime.fromtimestamp(at["utc_ns"] / 1e9, UTC).isoformat(timespec="milliseconds"), label)


def disk(label):
    for service, paths in {
        "gowa": ["/app/storages", "/app/statics"],
        "postgres": ["/var/lib/postgresql/data"],
    }.items():
        container = f"bi3li-gowa-eval-{service}-1"
        entries = docker("exec", container, "du", "-ks", *paths).splitlines()
        sizes = {path: int(size) for size, path in (entry.split(maxsplit=1) for entry in entries)}
        record("disk", label=label, service=service, kib=sizes)
        print(label, service, sizes)


def trace_rows():
    # A concurrent writer may be appending the last line; read completed rows.
    text = TRACE.read_text()
    return [json.loads(line) for line in text.split("\n")[:-1]]


def media(message_id):
    rows = {row["message_id"]: row for row in trace_rows()
            if row["kind"] == "webhook" and row.get("media") and row.get("message_id")
            and row.get("outgoing") is False}
    if not message_id:
        for row in rows.values():
            print(row["message_id"], row["media"], row["media_meta"])
        return
    if message_id not in rows:
        raise SystemExit("The ID was not captured as media from an authorized contact.")
    result = None
    for contact in dict.fromkeys(CONTACTS.read_text().splitlines()):
        query = urlencode({"phone": contact, "device_id": SLOT})
        try:
            result = api(f"/message/{quote(message_id, safe='')}/download?{query}")
            break
        except HTTPError as error:
            if error.code != 404:
                raise
    if result is None:
        raise SystemExit("Media is unavailable for the authorized chat.")
    url = urlsplit(result["file_url"])
    if not url.path.startswith("/statics/media/"):
        raise SystemExit("GoWA did not return a stored-media path.")
    path = url.path + ("?" + url.query if url.query else "")
    connection = HTTPConnection("127.0.0.1", 30126, timeout=20)
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            anonymous_status = response.status
        connection.request("GET", path, headers={"Authorization": authorization()})
        with connection.getresponse() as response:
            if response.status != 200:
                raise SystemExit(f"Stored media download returned HTTP {response.status}.")
            data = response.read(20_000_001)
            content_type = response.getheader("Content-Type")
    finally:
        connection.close()
    if not 0 < len(data) <= 20_000_000:
        raise SystemExit("The downloaded size is outside the lab fixture range.")
    digest = hashlib.sha256(data).digest()
    expected = rows[message_id]["media_meta"].get("file_sha256")
    matches = hmac.compare_digest(base64.b64encode(digest).decode(), expected) if expected else None
    details = {"size": len(data), "expected_size": result.get("file_size"), "sha256": digest.hex(),
               "provider_sha256_match": matches, "content_type": content_type,
               "anonymous_status": anonymous_status}
    record("media_check", message_id=message_id, **details)
    print(details)
    if matches is False or result.get("file_size", len(data)) != len(data):
        raise SystemExit("The download did not match provider metadata.")
    if anonymous_status not in (401, 403):
        raise SystemExit("The unauthenticated media request was not denied.")
    directory = LOCAL / "downloads"
    directory.mkdir(exist_ok=True)
    extension = {"image": ".jpg", "audio": ".ogg", "video": ".mp4", "document": ".pdf"}
    name = hashlib.sha256(message_id.encode()).hexdigest()[:20] + extension[rows[message_id]["media"]]
    (directory / name).write_bytes(data)
    print("Saved approved fixture:", (directory / name).relative_to(ROOT))


def report_resources(lines):
    starts = {}
    marks = sorted((row for row in lines if row["kind"] == "mark"), key=lambda row: row["monotonic_ns"])
    for mark_row in marks:
        phase, _, edge = mark_row["label"].rpartition("-")
        instant = mark_row["monotonic_ns"]
        if edge == "start":
            starts[phase] = instant
        if edge != "end" or phase not in starts:
            continue
        print(f"Resource phase {phase}: {(instant - starts[phase]) / 1e9:.1f} s")
        for service in SERVICES:
            rows = [row for row in lines if row["kind"] == "resource" and row["service"] == service
                    and starts[phase] <= row["monotonic_ns"] <= instant]
            elapsed = cpu = rx = tx = 0
            for before, after in pairwise(rows):
                if before["pid"] != after["pid"]:
                    continue
                elapsed += after["monotonic_ns"] - before["monotonic_ns"]
                cpu += after["cpu_us"] - before["cpu_us"]
                rx += after["rx_bytes"] - before["rx_bytes"]
                tx += after["tx_bytes"] - before["tx_bytes"]
            if elapsed > 0:
                memory = [row["working_set"] / 2**20 for row in rows]
                print(f"  {service}: n={len(rows)}, covered={elapsed / 1e9:.1f} s, "
                      f"mean CPU={100_000 * cpu / elapsed:.2f}% of one core, "
                      f"RAM median/peak={statistics.median(memory):.2f}/{max(memory):.2f} MiB, "
                      f"eth0 RX/TX={rx}/{tx} bytes")


def report():
    lines = trace_rows()
    events = [line for line in lines if line["kind"] in {"webhook", "websocket"} and line.get("message_id")]
    print("Message observations by channel, event and type:")
    for key, count in sorted(Counter(
        (line["kind"], line["event"], line["receipt"] or line["media"] or
         ("phone-out" if line["outgoing"] else "text-in")) for line in events
    ).items()):
        print(*key, count)
    paired = defaultdict(dict)
    duplicates = Counter()
    for line in sorted(events, key=lambda row: row["monotonic_ns"]):
        key = (line["event"], line["message_id"], line["receipt"])
        duplicates[(line["kind"], *key)] += 1
        paired[key].setdefault(line["kind"], line["monotonic_ns"])
    gaps = Counter()
    spans = defaultdict(list)
    for (event, _, receipt), channels in paired.items():
        if len(channels) == 2:
            spans[receipt or event].append((channels["webhook"] - channels["websocket"]) / 1e6)
        else:
            gaps.update(channels.keys())
    def latency(name, values):
        ordered = sorted(values)
        print(f"{name}: n={len(values)}, median={statistics.median(values):.2f} ms, "
              f"p95={ordered[math.ceil(len(ordered) * .95) - 1]:.2f} ms, max={ordered[-1]:.2f} ms")

    for name, values in sorted(spans.items()):
        latency(f"Webhook minus WebSocket {name}", values)
    sent = {row["label"].removeprefix("sent-"): row["observed_utc_ns"]
            for row in lines if row["kind"] == "phone_send"}
    expected = {row["label"].lower().removeprefix("expect-") for row in lines
                if row["kind"] == "mark" and row["label"].lower().startswith("expect-")} | sent.keys()
    for channel in ("webhook", "websocket"):
        first = {}
        for row in sorted(events, key=lambda entry: entry["monotonic_ns"]):
            if row["kind"] == channel and row["event"] == "message" and row["token"]:
                first.setdefault(row["token"], row["utc_ns"])
        durations = [(first[token] - sent[token]) / 1e6 for token in sent.keys() & first.keys()]
        if durations:
            latency(f"Phone send to {channel}", durations)
        if expected:
            print(channel, "missing expected tokens:", sorted(expected - first.keys()))
            if sent:
                expected_order = sorted(sent.keys() & first.keys(), key=sent.__getitem__)
                observed_order = sorted(sent.keys() & first.keys(), key=first.__getitem__)
                print(channel, "send order matched:", expected_order == observed_order)
    print("Logical keys only on one channel:", dict(gaps))
    print("Repeat channel observations:", sum(count - 1 for count in duplicates.values()))
    report_resources(lines)


def main():
    os.umask(0o077)
    LOCAL.mkdir(exist_ok=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("monitor", "allow", "mark", "disk", "media", "report", "status"))
    parser.add_argument("label", nargs="?")
    parser.add_argument("--utc", help="External synchronized send time for a sent-* marker")
    args = parser.parse_args()
    if args.action == "mark":
        mark(args.label or "", args.utc)
    elif args.action == "disk":
        disk(args.label or "snapshot")
    elif args.action == "media":
        media(args.label)
    elif args.action == "status":
        status = api(f"/devices/{SLOT}/status")
        print({key: status[key] for key in ("device_id", "is_connected", "is_logged_in")})
    else:
        {"monitor": monitor, "allow": allow, "report": report}[args.action]()


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        raise SystemExit(f"GoWA API returned HTTP {error.code}.") from None
