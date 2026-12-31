"""Forward signed, allowlisted GoWA events to the isolated Bi3Li staging API."""

import json
import os
import re
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from live_capture import CONTACTS, LOCAL, SLOT, api, docker, settings, verified

STAGE = LOCAL / "staging"
EVENT_LOG = STAGE / "webhooks.jsonl"
TARGET = "/api/v1/whatsapp/gowa/webhook/eval-a"
AUTH_HEADERS = (
    "X-Hub-Signature-256",
    "X-Webhook-Signature-256",
    "X-Webhook-Timestamp",
    "X-Webhook-Request-Id",
    "X-Webhook-Attempt",
)
LABEL = re.compile(r"\bm1265-[a-z0-9-]{1,32}\b", re.IGNORECASE)


def main() -> None:
    os.umask(0o077)
    endpoint = api(f"/devices/{SLOT}/webhook")
    gateway = urlsplit(endpoint["webhook_url"].split(",")[0]).hostname
    if gateway != docker(
        "network", "inspect", "bi3li-gowa-eval_default", "-f", "{{(index .IPAM.Config 0).Gateway}}"
    ):
        raise SystemExit("The webhook target is not on the expected local bridge.")
    source = docker("inspect", "bi3li-gowa-eval-gowa-1", "-f",
                    '{{(index .NetworkSettings.Networks "bi3li-gowa-eval_default").IPAddress}}')
    secret = settings()["GOWA_WEBHOOK_SECRET"].encode()
    allowed = set(CONTACTS.read_text().splitlines())
    if len(allowed) != 1:
        raise SystemExit("Exactly one previously authorized contact is required.")

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            arrived = time.time_ns()
            self.connection.settimeout(5)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.client_address[0] != source or self.path != TARGET or not 0 < size <= 524_288:
                    self.reply(403)
                    return
                if any(len(self.headers.get_all(header, [])) != 1 for header in AUTH_HEADERS):
                    self.reply(403)
                    return
                body = self.rfile.read(size)
                if not verified(self.headers, body, secret, arrived / 1e9):
                    self.reply(403)
                    return
                event = json.loads(body)
                payload = event["payload"]
                if (
                    event["device_id"] != SLOT or event["event"] not in ("message", "message.ack")
                    or not any(payload.get(key) in allowed for key in ("chat_id", "chat_lid"))
                ):
                    self.reply(204)
                    return
                if (STAGE / "pause-webhook").exists():
                    status = 503
                    forwarded = None
                else:
                    headers = {key: self.headers[key] for key in AUTH_HEADERS}
                    headers["Content-Type"] = "application/json"
                    connection = HTTPConnection("127.0.0.1", 8018, timeout=8)
                    try:
                        forwarded = time.time_ns()
                        connection.request("POST", TARGET, body=body, headers=headers)
                        with connection.getresponse() as response:
                            status = response.status
                            response.read()
                    except OSError:
                        status = 503
                    finally:
                        connection.close()
                match = LABEL.search(payload.get("body") or "")
                entry = {
                    "arrived_ns": arrived, "forwarded_ns": forwarded, "ack_ns": time.time_ns(),
                    "status": status, "event": event["event"],
                    "attempt": self.headers["X-Webhook-Attempt"],
                    "id": payload.get("id"), "ids": payload.get("ids"),
                    "receipt": payload.get("receipt_type"), "outgoing": payload.get("is_from_me"),
                    "label": match.group() if match else None,
                    "media": next((kind for kind in ("audio", "image", "video", "document")
                                   if kind in payload), None),
                }
                with EVENT_LOG.open("a") as log:
                    log.write(json.dumps(entry) + "\n")
                self.reply(status)
            except (ValueError, AttributeError, KeyError, TypeError):
                self.reply(400)

        def reply(self, status: int) -> None:
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer((gateway, 30128), Receiver) as receiver:
        print("Bi3Li staging bridge ready on the isolated GoWA network.", flush=True)
        receiver.serve_forever()


if __name__ == "__main__":
    main()
