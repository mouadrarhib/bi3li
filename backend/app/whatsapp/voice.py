import json
import re
import subprocess
from pathlib import Path

MAX_VOICE_BYTES = 16_000_000
# Allow one second for the browser to finish flushing its final audio chunk.
MAX_VOICE_SECONDS = 301
VOICE_INPUTS = {
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/webm": "matroska",
    "video/webm": "matroska",
    "audio/mp4": "mov",
    "video/mp4": "mov",
    "audio/m4a": "mov",
    "audio/x-m4a": "mov",
}
CODECS = {"ogg": {"opus", "vorbis"}, "matroska": {"opus", "vorbis"}, "mov": {"aac", "alac", "opus"}}


class InvalidVoice(Exception):
    pass


class VoiceProcessingUnavailable(Exception):
    pass


def _run(command: list[str], *, timeout: int) -> bytes:
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        ).stdout
    except OSError:
        raise VoiceProcessingUnavailable from None
    except subprocess.TimeoutExpired:
        raise InvalidVoice("Voice processing took too long. Try a shorter recording.") from None
    except subprocess.CalledProcessError:
        raise InvalidVoice("Couldn’t decode or convert this voice recording.") from None


def _probe(source: Path, demuxer: str, ffprobe: str) -> bool:
    with source.open("rb") as file:
        header = file.read(128)
    valid_header = {
        "ogg": header.startswith(b"OggS"),
        "matroska": header.startswith(b"\x1a\x45\xdf\xa3") and b"\x42\x82\x84webm" in header,
        "mov": header[4:8] == b"ftyp",
    }
    if not valid_header[demuxer]:
        raise InvalidVoice("Recording content does not match its declared format.")
    raw = _run(
        [
            ffprobe,
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-f",
            demuxer,
            *_mov_options(demuxer),
            "-show_entries",
            "stream=codec_type,codec_name,channels",
            "-of",
            "json",
            str(source),
        ],
        timeout=10,
    )
    try:
        streams = json.loads(raw)["streams"]
        (stream,) = streams
        codec = stream["codec_name"]
        channels = stream["channels"]
        if (
            stream["codec_type"] != "audio"
            or codec not in CODECS[demuxer]
            or not 1 <= channels <= 8
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise InvalidVoice(
            "Voice notes must contain one supported audio track and no video."
        ) from None
    return demuxer == "ogg" and codec == "opus" and channels == 1


def _mov_options(demuxer: str) -> list[str]:
    return ["-enable_drefs", "0", "-use_absolute_path", "0"] if demuxer == "mov" else []


def prepare_voice(source: Path, output: Path, *, mime: str, ffmpeg: str, ffprobe: str) -> bool:
    """Validate a recording and write OGG/Opus if it is not already compatible."""
    demuxer = VOICE_INPUTS[mime]
    compatible = _probe(source, demuxer, ffprobe)
    # WebM recordings may omit duration. Rebuild timestamps from decoded
    # samples so gaps or inaccurate input timestamps do not drive the limit.
    target = (
        ["-f", "null", "-"]
        if compatible
        else [
            "-ac",
            "1",
            "-ar",
            "48000",
            "-c:a",
            "libopus",
            "-b:a",
            "32k",
            "-fs",
            str(MAX_VOICE_BYTES + 1),
            "-f",
            "ogg",
            str(output),
        ]
    )
    progress = _run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-xerror",
            "-y",
            "-nostats",
            "-progress",
            "pipe:1",
            "-protocol_whitelist",
            "file",
            "-f",
            demuxer,
            *_mov_options(demuxer),
            "-threads",
            "1",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-af",
            "asetpts=N/SR/TB",
            "-t",
            str(MAX_VOICE_SECONDS + 1),
            *target,
        ],
        timeout=30,
    )
    samples = re.findall(rb"^out_time_us=([0-9]+)\r?$", progress, flags=re.MULTILINE)
    duration = max(map(int, samples), default=0)
    if duration <= 0:
        raise InvalidVoice("The recording contains no playable audio.")
    if duration > MAX_VOICE_SECONDS * 1_000_000:
        raise InvalidVoice("Voice notes must be five minutes or shorter.")
    return not compatible
