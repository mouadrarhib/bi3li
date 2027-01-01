import subprocess
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, LOCK_NB, flock
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from time import perf_counter
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.ffmpeg import run_ffmpeg_tool
from app.operations.storage import DISK_FAILURE_ERRNOS
from app.operations.telemetry import record_storage_failure
from app.transcription.errors import TranscriptionError
from app.transcription.provider import TranscriptionProvider
from app.transcription.schemas import TranscriptionResult
from app.whatsapp.media import AUDIO_DEMUXERS, FORMATS, MediaStorage, mime_base
from app.whatsapp.media_queries import owned_attachment
from app.whatsapp.voice import MAX_VOICE_SECONDS

SAMPLE_RATE = 16_000
SAMPLE_BYTES = 2


def _audio_storage_error(error: OSError) -> TranscriptionError:
    if error.errno in DISK_FAILURE_ERRNOS:
        record_storage_failure("media")
        return TranscriptionError("storage_unavailable", "Voice storage is temporarily unavailable.")
    return TranscriptionError("unavailable", "Audio conversion unavailable.")


def transcribe_attachment(
    db: Session,
    *,
    user_id: UUID,
    attachment_id: UUID,
    storage: MediaStorage,
    provider: TranscriptionProvider,
    conversion_timeout: float,
    max_audio_seconds: int = MAX_VOICE_SECONDS,
    concurrency: int = 0,
) -> TranscriptionResult:
    # Release the database connection before decoding audio or waiting for inference.
    with db.begin():
        attachment = owned_attachment(db, user_id=user_id, attachment_id=attachment_id)
        if attachment is None:
            raise TranscriptionError("not_found", "Attachment not found.")
        if attachment.download_after is not None:
            raise TranscriptionError("pending", "Attachment download is pending.")
        if attachment.storage_path != attachment_id.hex or not attachment.mime_type:
            raise TranscriptionError("not_found", "Attachment unavailable.")
        mime = mime_base(attachment.mime_type)
        if attachment.media_type != "audio" or mime not in AUDIO_DEMUXERS:
            raise TranscriptionError(
                "unsupported_audio", "Only audio attachments can be transcribed."
            )

    source = storage.path(attachment_id)
    started = perf_counter()
    with _transcription_slot(storage, concurrency):
        wav = _normalize_audio(
            source, mime, storage, timeout=conversion_timeout, max_audio_seconds=max_audio_seconds
        )
        transcript = provider.transcribe(wav)
    return TranscriptionResult(
        text=transcript.text,
        language=transcript.language,
        processing_duration_seconds=perf_counter() - started,
    )


@contextmanager
def _transcription_slot(storage: MediaStorage, concurrency: int) -> Iterator[None]:
    if not concurrency:
        yield
        return
    for slot in range(concurrency):
        try:
            if not storage.root.is_dir():
                raise TranscriptionError("not_found", "Attachment unavailable.")
            storage.require_private_root()
            handle = (storage.root / f".asr-slot-{slot}").open("a")
        except OSError as error:
            raise _audio_storage_error(error) from None
        with handle:
            try:
                flock(handle, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                continue
            except OSError as error:
                raise _audio_storage_error(error) from None
            yield
            return
    raise TranscriptionError("busy", "Transcription capacity reached.")


def _normalize_audio(
    source: Path, mime: str, storage: MediaStorage, *, timeout: float, max_audio_seconds: int,
) -> bytes:
    try:
        info = source.lstat()
        if not S_ISREG(info.st_mode):
            raise TranscriptionError("not_found", "Attachment unavailable.")
        storage.require_private_root()
        if not 0 < info.st_size <= FORMATS[mime].limit:
            raise TranscriptionError("invalid_audio", "Audio attachment size is invalid.")
    except FileNotFoundError:
        raise TranscriptionError("not_found", "Attachment unavailable.") from None
    except OSError as error:
        raise _audio_storage_error(error) from None

    try:
        # Bound decoded PCM and keep it off disk. One extra second detects overlong clips.
        pcm = run_ffmpeg_tool(
            [
                storage.ffmpeg,
                "-nostdin",
                "-loglevel",
                "error",
                "-xerror",
                "-filter_threads",
                "1",
                "-protocol_whitelist",
                "file",
                "-f",
                AUDIO_DEMUXERS[mime],
                "-threads",
                "1",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-af",
                "asetpts=N/SR/TB",
                "-t",
                str(max_audio_seconds + 1),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                "-f",
                "s16le",
                "pipe:1",
            ],
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired:
        raise TranscriptionError("timeout", "Audio conversion timed out.") from None
    except subprocess.CalledProcessError:
        raise TranscriptionError("invalid_audio", "Could not decode audio attachment.") from None
    except OSError as error:
        raise _audio_storage_error(error) from None

    if not pcm or len(pcm) % SAMPLE_BYTES:
        raise TranscriptionError("invalid_audio", "Attachment contains no playable audio.")
    if len(pcm) > max_audio_seconds * SAMPLE_RATE * SAMPLE_BYTES:
        raise TranscriptionError("invalid_audio", "Audio exceeds the transcription duration limit.")
    with BytesIO() as output:
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(SAMPLE_BYTES)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(pcm)
        return output.getvalue()
