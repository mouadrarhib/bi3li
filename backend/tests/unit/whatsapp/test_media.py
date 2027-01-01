import io
import json
from hashlib import sha256
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy.orm import Session

from app.conversations.models import Message, MessageAttachment
from app.core.config import WhatsAppSettings
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.media import InvalidMedia, MediaFile, MediaStorage, MediaTooLarge
from app.whatsapp.media_worker import download_next
from app.whatsapp.schemas import MediaLocation


@pytest.fixture
def settings():
    return WhatsAppSettings(
        _env_file=None,
        access_token="test-token",
        app_secret="test-secret",
        verify_token="test-verify",
        waba_id="123",
        phone_number_id="456",
        api_version="v99.0",
        authorized_recipient="12025550100",
        display_number="12025550101",
    )


def png_bytes():
    file = io.BytesIO()
    Image.new("RGB", (4, 4)).save(file, format="PNG")
    return file.getvalue()


def test_storage_checks_real_content_and_uses_private_generated_paths(tmp_path):
    storage = MediaStorage(tmp_path / "media")
    with storage.temporary() as path:
        media = storage.stage_upload(
            io.BytesIO(png_bytes()),
            path,
            mime="image/png",
            name="../../test.png",
            voice=False,
        )
        assert media.filename == "test.png"
        assert media.size == len(png_bytes())
        assert path.stat().st_mode & 0o077 == 0
    assert not path.exists()

    with storage.temporary() as path, pytest.raises(InvalidMedia):
        storage.stage_upload(
            io.BytesIO(b"not a png"), path, mime="image/png", name=None, voice=False
        )
    with storage.temporary() as path, pytest.raises(MediaTooLarge):
        storage.stage_upload(
            io.BytesIO(b"x" * 5_000_001), path, mime="image/png", name=None, voice=False
        )


def test_regular_audio_uses_the_configured_probe(tmp_path):
    storage = MediaStorage(tmp_path / "media", ffprobe="/tools/ffprobe")
    with (
        storage.temporary() as path,
        patch("app.whatsapp.media.subprocess.run") as probe,
    ):
        probe.return_value.stdout = json.dumps(
            {
                "streams": [{"codec_name": "mp3", "codec_type": "audio", "nb_read_packets": "1"}],
            }
        ).encode()
        media = storage.stage_upload(
            io.BytesIO(b"test audio"),
            path,
            mime="audio/mpeg",
            name="track.mp3",
            voice=False,
        )

    assert media.mime == "audio/mpeg"
    assert probe.call_args.args[0][0] == "/tools/ffprobe"
    assert probe.call_args.kwargs["timeout"] == 10


def test_client_uploads_and_sends_to_the_configured_number(settings, tmp_path):
    storage = MediaStorage(tmp_path / "media")
    handler = Mock(
        side_effect=[
            httpx.Response(200, json={"id": "789"}),
            httpx.Response(200, json={"messages": [{"id": "wamid.image"}]}),
        ]
    )
    with (
        storage.temporary() as path,
        WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client,
    ):
        media = storage.stage_upload(
            io.BytesIO(png_bytes()), path, mime="image/png", name="sample", voice=False
        )
        media_id = client.upload_media(media)
        assert (
            client.send_media(media, media_id, caption="Photo", message_id=uuid4()) == "wamid.image"
        )

    upload, send = [call.args[0] for call in handler.call_args_list]
    assert upload.url.path == "/v99.0/456/media"
    assert b'filename="sample.png"' in upload.content
    assert upload.headers["Authorization"] == "Bearer test-token"
    assert send.url.path == "/v99.0/456/messages"
    data = json.loads(send.content)
    assert data["to"] == settings.authorized_recipient
    assert data["image"] == {"id": "789", "caption": "Photo"}


def test_ogg_upload_declares_opus_and_voice_send_keeps_the_flag(settings, tmp_path):
    file = tmp_path / "note.ogg"
    file.write_bytes(b"validated ogg opus")
    media = MediaFile(
        file, "audio/ogg", file.stat().st_size, "sample-digest", file.name, voice=True
    )
    handler = Mock(
        side_effect=[
            httpx.Response(200, json={"id": "789"}),
            httpx.Response(200, json={"messages": [{"id": "wamid.voice"}]}),
        ]
    )
    with WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client:
        provider_id = client.upload_media(media)
        client.send_media(media, provider_id, caption=None, message_id=uuid4())

    upload, send = [call.args[0] for call in handler.call_args_list]
    assert b"Content-Type: audio/ogg; codecs=opus\r\n" in upload.content
    assert b'name="type"\r\n\r\naudio/ogg; codecs=opus\r\n' in upload.content
    assert json.loads(send.content)["audio"] == {"id": "789", "voice": True}


@pytest.mark.parametrize(
    "url", ["http://lookaside.fbsbx.com/media", "https://lookaside.fbsbx.com.example/media"]
)
def test_client_never_sends_bearer_to_unapproved_download_urls(settings, url):
    handler = Mock()
    with (
        WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client,
        pytest.raises(WhatsAppAPIError),
    ):
        list(
            client.iter_media_bytes(
                MediaLocation(
                    id="789",
                    url=url,
                    mime_type="image/png",
                    file_size=123,
                    sha256="example",
                )
            )
        )
    handler.assert_not_called()


def test_download_checks_deadline_before_buffering_small_chunks(settings):
    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"a"
            yield b"b"

    handler = Mock(return_value=httpx.Response(200, stream=SlowStream()))
    location = MediaLocation(
        id="789",
        url="https://lookaside.fbsbx.com/media",
        mime_type="audio/ogg",
        file_size=2,
        sha256="example",
    )
    with (
        WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client,
        patch("app.whatsapp.client.monotonic", side_effect=[0, 1, 91]),
    ):
        chunks = client.iter_media_bytes(location)
        assert next(chunks) == b"a"
        with pytest.raises(WhatsAppAPIError, match="timed out"):
            next(chunks)


def test_expired_download_is_retried_with_fresh_url_and_saved_only_after_validation(
    settings, tmp_path
):
    db = MagicMock(spec=Session)
    storage = MediaStorage(tmp_path / "media")
    payload = png_bytes()
    message = Message(user_id=uuid4(), conversation_id=uuid4())
    attachment = MessageAttachment(
        id=uuid4(),
        user_id=message.user_id,
        media_id="789",
        media_type="image",
        download_attempts=0,
    )
    locations = [f"https://lookaside.fbsbx.com/{version}" for version in ("expired", "fresh")]

    def location(url):
        return {
            "id": "789",
            "url": url,
            "mime_type": "image/png",
            "file_size": len(payload),
            "sha256": sha256(payload).hexdigest(),
        }

    transport = Mock(
        side_effect=[
            httpx.Response(200, json=location(locations[0])),
            httpx.Response(404),
            httpx.Response(200, json=location(locations[1])),
            httpx.Response(200, content=payload),
        ]
    )
    with (
        WhatsAppCloudClient(settings, transport=httpx.MockTransport(transport)) as client,
        patch("app.whatsapp.media_worker.claim_download", return_value=(attachment, message)),
        patch("app.realtime.service.connection_manager.publish") as publish,
    ):
        assert download_next(db, client, settings, storage)
        assert attachment.download_after is not None and attachment.storage_path is None
        publish.assert_not_called()

        assert download_next(db, client, settings, storage)
        publish.assert_called_once()

    requests = [call.args[0] for call in transport.call_args_list]
    assert [str(request.url) for request in requests[1::2]] == locations
    assert requests[0].url.params["phone_number_id"] == settings.phone_number_id
    assert attachment.download_after is None and attachment.download_attempts == 2
    assert attachment.storage_path == attachment.id.hex
    assert storage.path(attachment.id).read_bytes() == payload


def test_download_stops_after_retry_limit(settings, tmp_path):
    db = MagicMock(spec=Session)
    storage = MediaStorage(tmp_path / "media")
    client = Mock(spec=WhatsAppCloudClient)
    client.media_location.side_effect = WhatsAppAPIError("Resolve media", "timeout")
    attachment = MessageAttachment(id=uuid4(), media_id="789", download_attempts=4)
    message = Message(user_id=uuid4(), conversation_id=uuid4())

    with patch("app.whatsapp.media_worker.claim_download", return_value=(attachment, message)):
        assert download_next(db, client, settings, storage)

    assert attachment.download_attempts == 5
    assert attachment.storage_path is None
    assert attachment.download_after is None


@pytest.mark.parametrize(
    ("enabled", "direction", "media_type", "voice", "downloaded", "queued"),
    [
        (True, "inbound", "audio", True, True, True),
        (False, "inbound", "audio", True, True, False),
        (True, "inbound", "audio", False, True, False),
        (True, "inbound", "audio", None, True, False),
        (True, "inbound", "video", True, True, False),
        (True, "outbound", "audio", True, True, False),
        (True, "inbound", "audio", True, False, False),
    ],
)
def test_download_queues_only_successful_incoming_voice_notes(
    settings, tmp_path, enabled, direction, media_type, voice, downloaded, queued
):
    db = MagicMock(spec=Session)
    message = Message(
        id=uuid4(),
        user_id=uuid4(),
        conversation_id=uuid4(),
        direction=direction,
        provider_metadata={"media": {"voice": voice}},
    )
    attachment = MessageAttachment(
        id=uuid4(),
        user_id=message.user_id,
        message_id=message.id,
        media_type=media_type,
        download_attempts=0,
    )

    def download(_client, _storage, stored_attachment):
        if not downloaded:
            raise InvalidMedia("invalid test data")
        stored_attachment.storage_path = stored_attachment.id.hex

    def enqueue(session, stored_attachment):
        assert session is db
        assert stored_attachment is attachment
        assert stored_attachment.storage_path == attachment.id.hex
        db.begin.return_value.__exit__.assert_not_called()

    with (
        patch("app.whatsapp.media_worker.claim_download", return_value=(attachment, message)),
        patch("app.whatsapp.media_worker._download", side_effect=download),
        patch("app.whatsapp.media_worker.enqueue_transcription", side_effect=enqueue) as queue,
        patch("app.whatsapp.media_worker.storage_is_critical", return_value=False),
    ):
        assert download_next(
            db,
            Mock(spec=WhatsAppCloudClient),
            settings,
            Mock(spec=MediaStorage, root=tmp_path),
            auto_transcribe=enabled,
        )

    assert queue.call_count == int(queued)
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


def test_critical_space_does_not_claim_or_download_an_attachment(settings, tmp_path):
    storage = MediaStorage(tmp_path)
    db, client = Mock(spec=Session), Mock(spec=WhatsAppCloudClient)
    with (
        patch("app.whatsapp.media_worker.storage_is_critical", return_value=True),
        patch("app.whatsapp.media_worker.claim_download") as claim,
    ):
        assert not download_next(db, client, settings, storage)

    db.begin.assert_not_called()
    claim.assert_not_called()
    assert not client.mock_calls


def test_media_storage_error_preserves_job_and_retry_budget(settings, tmp_path):
    db = MagicMock(spec=Session)
    storage = MediaStorage(tmp_path)
    attachment = MessageAttachment(id=uuid4(), media_id="789", download_attempts=4)
    message = Message(user_id=uuid4(), conversation_id=uuid4())
    with (
        patch("app.whatsapp.media_worker.storage_is_critical", return_value=False),
        patch("app.whatsapp.media_worker.claim_download", return_value=(attachment, message)),
        patch("app.whatsapp.media_worker._download", side_effect=OSError("simulated storage write failure")),
        patch("app.whatsapp.media_worker.record_storage_failure") as alert,
    ):
        assert download_next(db, Mock(spec=WhatsAppCloudClient), settings, storage)

    alert.assert_called_once_with("media")
    assert attachment.download_after is not None
    assert attachment.download_attempts == 4
    assert attachment.storage_path is None
