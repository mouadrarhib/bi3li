import json
import subprocess
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from app.whatsapp.media import MediaStorage, MediaTooLarge
from app.whatsapp.voice import MAX_VOICE_BYTES, InvalidVoice, VoiceProcessingUnavailable

OGG = b"OggS recording bytes"
WEBM = b"\x1a\x45\xdf\xa3\x42\x82\x84webm recording bytes"
MP4 = b"\x00\x00\x00\x18ftypM4A recording bytes"
CONVERTED = b"OggS converted mono recording"


def probed(*streams):
    return json.dumps({"streams": streams}).encode()


def audio(codec: str, channels: int):
    return {"codec_type": "audio", "codec_name": codec, "channels": channels}


@pytest.mark.parametrize(
    ("mime", "data", "codec", "channels", "transcode"),
    [
        ("audio/webm", WEBM, "opus", 1, True),
        ("audio/mp4", MP4, "aac", 2, True),
        ("audio/x-m4a", MP4, "aac", 1, True),
        ("audio/ogg; codecs=opus", OGG, "opus", 1, False),
        ("audio/ogg", OGG, "opus", 2, True),
        ("audio/ogg", OGG, "vorbis", 1, True),
    ],
)
def test_voice_is_normalized_without_reencoding_compatible_input(
    tmp_path,
    mime,
    data,
    codec,
    channels,
    transcode,
):
    storage = MediaStorage(tmp_path / "media", ffmpeg="/tools/ffmpeg", ffprobe="/tools/ffprobe")

    def run(command, **options):
        assert options["timeout"] in (10, 30)
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        assert options["check"] is True
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        if command[0] == "/tools/ffprobe":
            return subprocess.CompletedProcess(command, 0, stdout=probed(audio(codec, channels)))
        assert command[0] == "/tools/ffmpeg"
        assert ("libopus" in command) is transcode
        if transcode:
            assert command[command.index("-ac") + 1] == "1"
            Path(command[-1]).write_bytes(CONVERTED)
        else:
            assert command[-3:] == ["-f", "null", "-"]
        return subprocess.CompletedProcess(
            command, 0, stdout=b"out_time_us=2300000\nprogress=end\n"
        )

    with (
        patch("app.whatsapp.voice.subprocess.run", side_effect=run) as process,
        storage.temporary() as path,
    ):
        result = storage.stage_upload(BytesIO(data), path, mime=mime, name="note.webm", voice=True)
        expected = CONVERTED if transcode else data
        assert path.read_bytes() == expected
        assert (result.voice, result.type, result.mime, result.filename) == (
            True,
            "audio",
            "audio/ogg",
            "note.ogg",
        )
        assert result.sha256 == sha256(expected).hexdigest()
        assert (result.source_sha256 or result.sha256) == sha256(data).hexdigest()
        assert list(storage.root.iterdir()) == [path]

    assert process.call_count == 2
    assert not list(storage.root.iterdir())


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ("missing", VoiceProcessingUnavailable),
        ("timeout", InvalidVoice),
        ("too_long", InvalidVoice),
        ("empty", InvalidVoice),
        ("video_track", InvalidVoice),
        ("bad_container", InvalidVoice),
    ],
)
def test_voice_validation_rejects_unsafe_or_unusable_recordings(tmp_path, failure, error):
    storage = MediaStorage(tmp_path / "media")

    def run(command, **_options):
        if command[0] == "ffprobe":
            if failure == "missing":
                raise FileNotFoundError
            streams = [audio("opus", 1)]
            if failure == "video_track":
                streams.append({"codec_type": "video", "codec_name": "vp8"})
            return subprocess.CompletedProcess(command, 0, stdout=probed(*streams))
        Path(command[-1]).write_bytes(b"partial audio")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 30)
        duration = b"302000000" if failure == "too_long" else b"0"
        return subprocess.CompletedProcess(command, 0, stdout=b"out_time_us=" + duration + b"\n")

    with (
        patch("app.whatsapp.voice.subprocess.run", side_effect=run) as process,
        storage.temporary() as path,
        pytest.raises(error),
    ):
        voice = b"not really WebM" if failure == "bad_container" else WEBM
        storage.stage_upload(BytesIO(voice), path, mime="audio/webm", name=None, voice=True)
    if failure == "bad_container":
        process.assert_not_called()
    elif failure == "video_track":
        process.assert_called_once()
    assert not list(storage.root.iterdir())


def test_voice_larger_than_upload_limit_is_rejected_before_probing(tmp_path):
    storage = MediaStorage(tmp_path / "media")
    with (
        storage.temporary() as path,
        patch("app.whatsapp.voice.subprocess.run") as process,
        pytest.raises(MediaTooLarge),
    ):
        storage.stage_upload(
            BytesIO(b"x" * (MAX_VOICE_BYTES + 1)),
            path,
            mime="audio/ogg",
            name=None,
            voice=True,
        )
    process.assert_not_called()
