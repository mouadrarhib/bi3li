"""Run Bi3Li's existing file checks in temporary storage, without its database."""

import argparse
import hashlib
import json
import tempfile
import wave
from io import BytesIO
from pathlib import Path

from app.core.config import ASRSettings
from app.transcription.provider import FihriaProvider
from app.transcription.service import _normalize_audio
from app.whatsapp.media import MediaStorage, get_format, mime_base, validate_content
from app.whatsapp.voice import MAX_VOICE_SECONDS

MIME_TYPES = {
    ".jpg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4",
    ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".pdf": "application/pdf",
}


def check(path, mime, asr_port):
    spec = get_format(mime)
    if not 0 < path.stat().st_size <= spec.limit:
        raise ValueError("File is outside Bi3Li's size limit.")
    validate_content(path, mime)
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    details = {"file": path.name, "mime": mime, "bytes": path.stat().st_size, "sha256": digest}
    if spec.type == "audio":
        with tempfile.TemporaryDirectory(prefix="bi3li-gowa-") as directory:
            storage = MediaStorage(Path(directory))
            with storage.temporary() as temp:
                temp.write_bytes(path.read_bytes())
                wav = _normalize_audio(temp, mime, storage, timeout=15, max_audio_seconds=MAX_VOICE_SECONDS)
        with wave.open(BytesIO(wav), "rb") as decoded:
            details["wav"] = {"rate": decoded.getframerate(), "channels": decoded.getnchannels(),
                              "bits": 8 * decoded.getsampwidth(),
                              "seconds": round(decoded.getnframes() / decoded.getframerate(), 3)}
        if asr_port:
            provider = FihriaProvider(ASRSettings(base_url=f"http://127.0.0.1:{asr_port}/", _env_file=None))
            result = provider.transcribe(wav)
            details["local_fihria"] = {"text": result.text, "language": result.language}
    print(json.dumps(details, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--mime", help="Use the actual normalized MIME metadata for one downloaded file.")
    parser.add_argument("--local-asr-port", type=int, help="Optional explicitly selected loopback fihrIA server.")
    args = parser.parse_args()
    if args.mime and len(args.files) != 1:
        parser.error("--mime requires one file")
    for path in args.files:
        mime = mime_base(args.mime) if args.mime else MIME_TYPES[path.suffix.lower()]
        check(path.resolve(), mime, args.local_asr_port)


if __name__ == "__main__":
    main()
