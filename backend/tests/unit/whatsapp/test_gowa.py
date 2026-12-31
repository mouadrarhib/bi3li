import json
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest

from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError, send_message_id
from app.whatsapp.gowa_config import GoWADeviceSettings
from app.whatsapp.gowa_schemas import chat_identity
from app.whatsapp.media import MediaFile
from app.whatsapp.schemas import ResolvedMedia

JID = "12025550101@s.whatsapp.net"
ORIGIN = "http://127.0.0.1:30126"
DEVICE = GoWADeviceSettings(api_key="a" * 32, webhook_secret="b" * 32)


def envelope(results):
    return {"code": "SUCCESS", "results": results}


def test_send_uses_device_key_validates_identity_and_uses_stable_idempotency_key():
    message_id = uuid4()
    expected = send_message_id(JID, message_id)
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer " + "a" * 32
        if request.method == "GET":
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "device_id": "eval-a",
                        "jid": JID,
                        "is_connected": True,
                        "is_logged_in": True,
                    }
                ),
            )
        assert request.headers["Idempotency-Key"] == str(message_id)
        assert json.loads(request.content) == {"phone": "12025550103", "message": "Hello"}
        return httpx.Response(200, json=envelope({"message_id": expected}))

    with GoWAClient(
        ORIGIN,
        "eval-a",
        DEVICE,
        jid=JID,
        recipient="12025550103",
        transport=httpx.MockTransport(handle),
    ) as client:
        assert client.send_text("Hello", message_id=message_id) == expected
    assert calls == [("GET", "/devices/eval-a/status"), ("POST", "/send/message")]


@pytest.mark.parametrize("status", [200, 503])
def test_readiness_fails_on_changed_account_or_database_failure(status):
    def handle(request):
        assert request.url.path == "/devices/eval-a/status"
        return httpx.Response(
            status,
            json=envelope(
                {
                    "device_id": "eval-a",
                    "jid": "12025550109@s.whatsapp.net",
                    "is_connected": True,
                    "is_logged_in": True,
                }
            ),
        )

    with GoWAClient(
        ORIGIN, "eval-a", DEVICE, jid=JID, transport=httpx.MockTransport(handle)
    ) as client:
        error = GoWAConnectionError if status == 200 else WhatsAppAPIError
        with pytest.raises(error):
            client.connected_status()


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example/statics/media/file?device_id=eval-a&sig=a",
        f"{ORIGIN}/statics/media/file?device_id=eval-b&sig=a",
        f"{ORIGIN}/statics/media/file?device_id=eval-a",
        f"{ORIGIN}/statics/media/%2e%2e/qrcode/file?device_id=eval-a&sig=a",
    ],
)
def test_media_rejects_cross_device_unsigned_or_untrusted_paths_before_transport(url):
    def handle(_request):
        pytest.fail("An unsafe URL must not reach the HTTP client")

    with (
        GoWAClient(ORIGIN, "eval-a", DEVICE, transport=httpx.MockTransport(handle)) as client,
        pytest.raises(WhatsAppAPIError),
    ):
        list(
            client.iter_media_bytes(
                ResolvedMedia(
                    url=url,
                    mime_type="audio/ogg",
                    file_size=4,
                    sha256="x",
                )
            )
        )


def test_octet_stream_is_selected_by_authenticated_metadata_without_redirects():
    body = b"test contents"
    writes = []

    def handle(request):
        writes.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer " + "a" * 32
        if request.url.path.startswith("/devices"):
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "device_id": "eval-a",
                        "jid": JID,
                        "is_connected": True,
                        "is_logged_in": True,
                    }
                ),
            )
        if request.url.path.startswith("/message"):
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "message_id": "abc",
                        "media_type": "document",
                        "file_size": len(body),
                        "file_url": f"{ORIGIN}/statics/media/file?device_id=eval-a&sig=a",
                    }
                ),
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "application/octet-stream"},
            stream=httpx.ByteStream(body),
        )

    with GoWAClient(
        ORIGIN, "eval-a", DEVICE, jid=JID, transport=httpx.MockTransport(handle)
    ) as client:
        media = client.media_location(
            "abc",
            "12025550103@s.whatsapp.net",
            media_type="document",
            mime="application/pdf",
            size=len(body),
            digest=sha256(body).hexdigest(),
        )
        assert media.mime_type == "application/pdf"
        assert b"".join(client.iter_media_bytes(media)) == body
    assert writes == ["/devices/eval-a/status", "/message/abc/download", "/statics/media/file"]


def test_keeps_lids_distinct_from_numerically_identical_phone_numbers():
    assert chat_identity("12025550101@lid") == "12025550101@lid"
    assert chat_identity(JID) == "12025550101"
    assert chat_identity("123456789@g.us") is None


@pytest.mark.parametrize(
    ("endpoint", "filename", "mime", "voice"),
    [
        ("image", "test.jpg", "image/jpeg", False),
        ("audio", "test.ogg", "audio/ogg", True),
        ("video", "test.mp4", "video/mp4", False),
        ("file", "test.pdf", "application/pdf", False),
    ],
)
def test_media_send_multipart_contract_without_provider_upload(
    tmp_path, endpoint, filename, mime, voice
):
    source = tmp_path / filename
    source.write_bytes(b"wire fixture")
    message_id = uuid4()
    expected = send_message_id(JID, message_id)
    outgoing = MediaFile(source, mime, source.stat().st_size, "test", filename, voice)

    def handle(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "device_id": "eval-a",
                        "jid": JID,
                        "is_connected": True,
                        "is_logged_in": True,
                    }
                ),
            )
        assert request.method == "POST" and request.url.path == "/send/" + endpoint
        body = request.read()
        assert f'name="{endpoint}"; filename="{filename}"'.encode() in body
        assert ("Content-Type: " + mime).encode() in body
        assert (b'name="ptt"\r\n\r\ntrue' in body) == voice
        assert request.headers["Idempotency-Key"] == str(message_id)
        return httpx.Response(200, json=envelope({"message_id": expected}))

    with GoWAClient(
        ORIGIN,
        "eval-a",
        DEVICE,
        jid=JID,
        recipient="12025550103",
        transport=httpx.MockTransport(handle),
    ) as client:
        assert client.upload_media(outgoing) is None
        assert client.send_media(outgoing, None, caption=None, message_id=message_id) == expected
