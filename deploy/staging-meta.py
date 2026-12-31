"""Synthetic read-only Graph API and media fixture, used only on the staging network."""

import json
import os
import ssl
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from re import fullmatch
from urllib.parse import urlsplit

VOICE = Path("/fixture/voice.ogg").read_bytes()
LONG_VOICE = Path("/fixture/long.ogg").read_bytes()
BENCH_MEDIA = Path("/capacity-media")


class MetaFixture(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/v99.0/123":
            self.send_json({"id": "123"})
        elif path == "/v99.0/123/phone_numbers":
            self.send_json({"data": [{"id": "456", "display_phone_number": "+12025550101"}]})
        elif path in {"/v99.0/1001", "/v99.0/1002", "/v99.0/1003"}:
            long = path.endswith("1003")
            audio = LONG_VOICE if long else VOICE
            self.send_json({
                "id": path.rsplit("/", 1)[-1],
                "url": f"https://lookaside.fbsbx.com/{'long' if long else 'fixture'}.ogg",
                "mime_type": "audio/ogg",
                "sha256": sha256(audio).hexdigest(),
                "file_size": len(audio),
            })
        elif path in {"/fixture.ogg", "/long.ogg"}:
            audio = LONG_VOICE if path == "/long.ogg" else VOICE
            self.send_response(200)
            self.send_header("Content-Type", "audio/ogg")
            self.send_header("Content-Length", str(len(audio)))
            self.end_headers()
            self.wfile.write(audio)
        elif match := fullmatch(r"/(v99\.0|capacity)/([2-9][0-9]{3})", path):
            route, media_id = match.groups()
            for suffix, mime in (("ogg", "audio/ogg"), ("png", "image/png")):
                asset = BENCH_MEDIA / f"{media_id}.{suffix}"
                if not asset.is_file():
                    continue
                data = asset.read_bytes()
                if route == "v99.0":
                    self.send_json({"id": media_id, "url": f"https://lookaside.fbsbx.com/capacity/{media_id}",
                                    "mime_type": mime, "sha256": sha256(data).hexdigest(), "file_size": len(data)})
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                return
            self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        record = os.environ.get("BI3LI_TEST_AMBIGUOUS_FILE")
        if record and self.path == "/v99.0/456/messages":
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with open(record, "a", encoding="utf-8") as sink:
                sink.write(payload["biz_opaque_callback_data"] + "\n")
            self.send_error(503, "Simulated ambiguous response")
            return
        self.send_error(405, "Staging fixture never dispatches")

    def send_json(self, payload: dict) -> None:
        encoded = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 443), MetaFixture) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain("/fixture/meta.pem", "/fixture/meta.key")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.serve_forever()
