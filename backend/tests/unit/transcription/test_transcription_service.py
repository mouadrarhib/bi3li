import subprocess
import wave
from io import BytesIO
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.conversations.models import MessageAttachment
from app.transcription.errors import TranscriptionError
from app.transcription.provider import Transcript, TranscriptionProvider
from app.transcription.service import transcribe_attachment
from app.whatsapp.media import MediaStorage
from app.whatsapp.voice import MAX_VOICE_SECONDS


@pytest.fixture
def transcription_job(tmp_path):
    db = MagicMock(spec=Session)
    provider = Mock(spec=TranscriptionProvider)
    attachment = MessageAttachment(
        id=uuid4(), user_id=uuid4(), media_type="audio", mime_type="audio/ogg"
    )
    attachment.storage_path = attachment.id.hex
    storage = MediaStorage(tmp_path / "media", ffmpeg="/tools/ffmpeg")
    storage.root.mkdir(mode=0o700)
    storage.path(attachment.id).write_bytes(b"original audio")

    with patch("app.transcription.service.owned_attachment", return_value=attachment) as lookup:
        yield db, provider, attachment, storage, lookup


def run_job(job):
    db, provider, attachment, storage, _ = job
    return transcribe_attachment(
        db,
        user_id=attachment.user_id,
        attachment_id=attachment.id,
        storage=storage,
        provider=provider,
        conversion_timeout=12,
    )


@pytest.mark.parametrize(("mime", "demuxer"), [("audio/ogg", "ogg"), ("audio/mpeg", "mp3")])
def test_normalizes_owned_audio_and_releases_resources_before_inference(
    transcription_job, mime, demuxer
):
    db, provider, attachment, storage, lookup = transcription_job
    attachment.mime_type = mime
    source = storage.path(attachment.id)

    def convert(command, *, timeout, start_new_session):
        assert timeout == 12
        assert start_new_session
        assert command[0] == "/tools/ffmpeg"
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        assert command[command.index("-f") + 1] == demuxer
        assert command[command.index("-i") + 1] == str(source)
        assert command[command.index("-ac") + 1] == "1"
        assert command[command.index("-ar") + 1] == "16000"
        assert command[command.index("-c:a") + 1] == "pcm_s16le"
        assert command[-3:] == ["-f", "s16le", "pipe:1"]
        return b"\1\0" * 64

    def infer(wav):
        with wave.open(BytesIO(wav), "rb") as decoded:
            assert (decoded.getnchannels(), decoded.getsampwidth(), decoded.getframerate()) == (
                1,
                2,
                16_000,
            )
            assert decoded.readframes(decoded.getnframes()) == b"\1\0" * 64
        assert list(storage.root.iterdir()) == [source]
        db.begin.return_value.__exit__.assert_called_once()
        return Transcript("التلفون ديالي", "Darija")

    provider.transcribe.side_effect = infer
    with (
        patch("app.transcription.service.run_ffmpeg_tool", side_effect=convert),
        patch("app.transcription.service.perf_counter", side_effect=[5.0, 6.25]),
    ):
        result = run_job(transcription_job)

    lookup.assert_called_once_with(db, user_id=attachment.user_id, attachment_id=attachment.id)
    assert result.model_dump() == {
        "text": "التلفون ديالي",
        "language": "Darija",
        "processing_duration_seconds": 1.25,
    }
    assert source.read_bytes() == b"original audio"


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        ("decode", "invalid_audio"),
        ("empty", "invalid_audio"),
        ("partial_sample", "invalid_audio"),
        ("too_long", "invalid_audio"),
        ("conversion_timeout", "timeout"),
        ("missing_ffmpeg", "unavailable"),
        ("provider_timeout", "timeout"),
    ],
)
def test_conversion_failures_leave_no_transcription_files(transcription_job, failure, kind):
    _, provider, attachment, storage, _ = transcription_job
    provider.transcribe.side_effect = TranscriptionError("timeout", "Server timed out.")

    def convert(command, **_options):
        if failure == "decode":
            raise subprocess.CalledProcessError(1, command)
        if failure == "conversion_timeout":
            raise subprocess.TimeoutExpired(command, 12)
        if failure == "missing_ffmpeg":
            raise FileNotFoundError
        sizes = {"empty": 0, "partial_sample": 1, "too_long": (MAX_VOICE_SECONDS * 16000 + 1) * 2}
        return bytes(sizes.get(failure, 128))

    with (
        patch("app.transcription.service.run_ffmpeg_tool", side_effect=convert),
        pytest.raises(TranscriptionError) as error,
    ):
        run_job(transcription_job)

    assert error.value.kind == kind
    assert list(storage.root.iterdir()) == [storage.path(attachment.id)]
    assert provider.transcribe.call_count == (1 if failure == "provider_timeout" else 0)


@pytest.mark.parametrize(
    ("problem", "kind"), [("public_directory", "unavailable"), ("symlink", "not_found")]
)
def test_audio_conversion_rejects_unsafe_local_storage(transcription_job, problem, kind):
    _, _, attachment, storage, _ = transcription_job
    if problem == "public_directory":
        storage.root.chmod(0o755)
    else:
        source = storage.path(attachment.id)
        source.unlink()
        source.symlink_to("another-attachment")

    with (
        patch("app.transcription.service.run_ffmpeg_tool") as ffmpeg,
        pytest.raises(TranscriptionError) as error,
    ):
        run_job(transcription_job)

    assert error.value.kind == kind
    ffmpeg.assert_not_called()
