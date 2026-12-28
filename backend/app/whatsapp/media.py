import hashlib
import json
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Literal
from uuid import UUID

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.whatsapp.voice import MAX_VOICE_BYTES, VOICE_INPUTS, InvalidVoice, prepare_voice

MediaType = Literal["image", "document", "audio", "video"]
MAX_MEDIA_BYTES = 100_000_000
MAX_MULTIPART_BYTES = MAX_MEDIA_BYTES + 64 * 1024
CHUNK_SIZE = 64 * 1024
SUPPORTED_MEDIA_TYPES = ("image", "document", "audio", "video")


class InvalidMedia(Exception):
    pass


class MediaTooLarge(InvalidMedia):
    pass


@dataclass(frozen=True)
class Format:
    type: MediaType
    extension: str
    limit: int


FORMATS = {
    "image/jpeg": Format("image", ".jpg", 5_000_000),
    "image/png": Format("image", ".png", 5_000_000),
    "application/pdf": Format("document", ".pdf", MAX_MEDIA_BYTES),
    "audio/ogg": Format("audio", ".ogg", MAX_VOICE_BYTES),
    "audio/mpeg": Format("audio", ".mp3", 16_000_000),
    "video/mp4": Format("video", ".mp4", 16_000_000),
}


def mime_base(mime: str | None) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def get_format(mime: str) -> Format:
    if mime not in FORMATS:
        raise InvalidMedia("Unsupported media format.")
    return FORMATS[mime]


def safe_filename(name: str | None, mime: str) -> str:
    extension = get_format(mime).extension
    leaf = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = leaf.rsplit(".", 1)[0] if "." in leaf else leaf
    stem = "".join(char for char in stem if char.isprintable() and char not in '/\\:*?"<>|')
    return (stem[:150].strip(" .") or "attachment") + extension


@dataclass(frozen=True)
class MediaFile:
    path: Path
    mime: str
    size: int
    sha256: str
    filename: str
    voice: bool = False
    source_sha256: str | None = None

    @property
    def type(self) -> MediaType:
        return FORMATS[self.mime].type


def _validate_av(path: Path, mime: str, ffprobe: str) -> None:
    demuxer = {"video/mp4": "mov", "audio/ogg": "ogg", "audio/mpeg": "mp3"}[mime]
    command = [
        ffprobe,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        "-count_packets",
        "-show_entries",
        "stream=codec_name,codec_type,nb_read_packets:format_tags=major_brand",
        "-of",
        "json",
    ]
    if mime == "video/mp4":
        command += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    try:
        result = subprocess.run(
            [*command, str(path.absolute())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        )
        info = json.loads(result.stdout)
        streams = sorted((stream["codec_type"], stream["codec_name"]) for stream in info["streams"])
        if any(int(stream.get("nb_read_packets", 0)) <= 0 for stream in info["streams"]):
            raise InvalidMedia("Media contains an empty track.")
        video_streams = [[("video", "h264")], [("audio", "aac"), ("video", "h264")]]
        brand = info.get("format", {}).get("tags", {}).get("major_brand", "").strip()
        if mime == "video/mp4" and streams in video_streams and brand not in ("", "qt"):
            return
        if mime == "audio/ogg" and streams == [("audio", "opus")]:
            return
        if mime == "audio/mpeg" and streams == [("audio", "mp3")]:
            return
    except (subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    raise InvalidMedia("Invalid media container or unsupported codec.")


def validate_content(path: Path, mime: str, *, ffprobe: str = "ffprobe") -> None:
    try:
        if mime.startswith("image/"):
            expected = {"image/png": "PNG", "image/jpeg": "JPEG"}[mime]
            try:
                with Image.open(path, formats=[expected]) as image:
                    if image.width * image.height > 25_000_000:
                        raise InvalidMedia("Image dimensions are too large.")
                    image.verify()
                with Image.open(path, formats=[expected]) as image:
                    image.load()
            except OSError:
                raise InvalidMedia("Invalid or incomplete image.") from None
        elif mime == "application/pdf":
            with path.open("rb") as file:
                document = PdfReader(file, strict=True)
                if document.is_encrypted or document.root_object.get("/Type") != "/Catalog":
                    raise InvalidMedia("Invalid or encrypted PDF.")
        else:
            if mime == "video/mp4":
                with path.open("rb") as file:
                    if file.read(8)[4:] != b"ftyp":
                        raise InvalidMedia("Invalid MP4 container.")
            _validate_av(path, mime, ffprobe)
    except (
        PyPdfError,
        Image.DecompressionBombError,
        SyntaxError,
        ValueError,
        EOFError,
        RecursionError,
        IndexError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        raise InvalidMedia("File content does not match its media type.") from None


class MediaStorage:
    def __init__(self, root: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self.root = root.resolve()
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    def path(self, attachment_id: UUID) -> Path:
        return self.root / attachment_id.hex

    @contextmanager
    def temporary(self) -> Iterator[Path]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise PermissionError("Media directory must be private.")
        with NamedTemporaryFile(dir=self.root, prefix=".partial-", delete=False) as temporary:
            path = Path(temporary.name)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)

    def stage_upload(
        self, source: BinaryIO, path: Path, *, mime: str, name: str | None, voice: bool
    ) -> MediaFile:
        mime = mime_base(mime)
        if voice and mime not in VOICE_INPUTS:
            raise InvalidVoice("Voice recordings must be WebM, MP4/M4A, or OGG audio.")
        limit = MAX_VOICE_BYTES if voice else get_format(mime).limit
        size = 0
        digest = hashlib.sha256()
        with path.open("wb") as output:
            while chunk := source.read(CHUNK_SIZE):
                size += len(chunk)
                if size > limit:
                    raise MediaTooLarge("File exceeds the WhatsApp size limit.")
                digest.update(chunk)
                output.write(chunk)
        if not size:
            raise InvalidMedia("File is empty.")
        if voice:
            with self.temporary() as converted:
                if prepare_voice(
                    path, converted, mime=mime, ffmpeg=self.ffmpeg, ffprobe=self.ffprobe
                ):
                    size = converted.stat().st_size
                    if size > MAX_VOICE_BYTES:
                        raise MediaTooLarge("Converted voice note exceeds the WhatsApp size limit.")
                    if size == 0:
                        raise InvalidVoice("Couldn’t convert this voice recording.")
                    with converted.open("rb") as file:
                        converted_hash = hashlib.file_digest(file, "sha256").hexdigest()
                    converted.replace(path)
                    return MediaFile(
                        path,
                        "audio/ogg",
                        size,
                        converted_hash,
                        safe_filename(name, "audio/ogg"),
                        voice=True,
                        source_sha256=digest.hexdigest(),
                    )
            mime = "audio/ogg"
            return MediaFile(
                path, mime, size, digest.hexdigest(), safe_filename(name, mime), voice=True
            )
        validate_content(path, mime, ffprobe=self.ffprobe)
        return MediaFile(path, mime, size, digest.hexdigest(), safe_filename(name, mime))


def valid_media_id(value: str) -> bool:
    return re.fullmatch(r"[0-9]{1,255}", value) is not None
