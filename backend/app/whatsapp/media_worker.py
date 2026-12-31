import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from logging import getLogger

from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.conversations.models import MessageAttachment
from app.core.config import MediaSettings, WhatsAppSettings
from app.db.session import get_session_factory
from app.operations.telemetry import Heartbeat
from app.realtime.schemas import ConversationEvent, ConversationEventData
from app.realtime.service import event_transaction
from app.transcription.queries import enqueue_transcription
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.media import (
    InvalidMedia,
    MediaQuotaExceeded,
    MediaStorage,
    get_format,
    mime_base,
    safe_filename,
    validate_content,
)
from app.whatsapp.media_queries import claim_download

MAX_ATTEMPTS = 5
logger = getLogger(__name__)


def _run_job(
    client: WhatsAppCloudClient,
    settings: WhatsAppSettings,
    storage: MediaStorage,
    auto_transcribe: bool,
) -> bool:
    factory = get_session_factory()
    with factory() as db:
        return download_next(db, client, settings, storage, auto_transcribe=auto_transcribe)


async def _run_worker(
    stop: asyncio.Event, settings: WhatsAppSettings, storage: MediaStorage, auto_transcribe: bool
) -> None:
    heartbeat = Heartbeat("media")
    with WhatsAppCloudClient(settings) as client:
        while not stop.is_set():
            try:
                worked = await asyncio.to_thread(
                    _run_job, client, settings, storage, auto_transcribe
                )
            except (SQLAlchemyError, ValidationError, OSError):
                logger.warning("WhatsApp media queue unavailable")
                worked = False
            else:
                heartbeat.beat()
            if not worked:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except TimeoutError:
                    continue


@asynccontextmanager
async def media_worker_lifespan(_app: FastAPI, *, auto_transcribe: bool = False):
    try:
        settings = WhatsAppSettings()
        media_settings = MediaSettings()
        storage = MediaStorage(
            media_settings.directory, ffprobe=media_settings.ffprobe, policy=media_settings
        )
    except (ValidationError, OSError, RuntimeError):
        yield
        return
    stop = asyncio.Event()
    task = asyncio.create_task(_run_worker(stop, settings, storage, auto_transcribe))
    try:
        yield
    finally:
        stop.set()
        await task


def download_next(
    db: Session,
    client: WhatsAppCloudClient,
    settings: WhatsAppSettings,
    storage: MediaStorage,
    *,
    auto_transcribe: bool = False,
) -> bool:
    with event_transaction(db) as events:
        job = claim_download(
            db,
            now=datetime.now(UTC),
            waba_id=settings.waba_id,
            phone_number_id=settings.phone_number_id,
        )
        if job is None:
            return False
        attachment, message = job
        attachment.download_attempts += 1
        try:
            _download(client, storage, attachment)
        except MediaQuotaExceeded:
            attachment.download_attempts -= 1
            attachment.download_after = datetime.now(UTC) + timedelta(minutes=5)
            return True
        except (OSError, WhatsAppAPIError):
            if attachment.download_attempts < MAX_ATTEMPTS:
                attachment.download_after = datetime.now(UTC) + timedelta(
                    seconds=15 * 2 ** (attachment.download_attempts - 1)
                )
                return True
        except InvalidMedia:
            pass
        else:
            metadata = (message.provider_metadata or {}).get("media")
            if (
                auto_transcribe
                and message.direction == "inbound"
                and attachment.media_type == "audio"
                and isinstance(metadata, dict)
                and metadata.get("voice") is True
            ):
                enqueue_transcription(db, attachment)
        attachment.download_after = None
        events.append(
            (
                message.user_id,
                ConversationEvent(
                    type="conversation.updated",
                    data=ConversationEventData(conversation_id=message.conversation_id),
                ),
            )
        )
        return True


def _download(
    client: WhatsAppCloudClient, storage: MediaStorage, attachment: MessageAttachment
) -> None:
    if attachment.media_type == "document" and not storage.allow_customer_documents:
        raise InvalidMedia("Document files are not enabled.")
    if attachment.media_id is None:
        raise InvalidMedia("Missing provider media ID.")
    # Resolve the short-lived URL again on every attempt, including after an expired URL.
    location = client.media_location(attachment.media_id)
    mime = mime_base(location.mime_type)
    spec = get_format(mime)
    if spec.type != attachment.media_type or location.file_size > spec.limit:
        raise InvalidMedia("Media metadata does not match the attachment.")
    digest = sha256()
    size = 0
    with storage.temporary() as path:
        # Do not fetch a payload that cannot be stored, even if the webhook is valid.
        if location.file_size > storage.remaining_capacity():
            raise MediaQuotaExceeded("Private media capacity reached.")
        chunks = client.iter_media_bytes(location)
        try:
            with path.open("wb") as output:
                for chunk in chunks:
                    size += len(chunk)
                    if size > location.file_size:
                        raise InvalidMedia("Downloaded file exceeds its expected size.")
                    digest.update(chunk)
                    output.write(chunk)
        finally:
            chunks.close()
        if size != location.file_size:
            raise WhatsAppAPIError("Download WhatsApp media", "response")
        try:
            if location.sha256 not in (digest.hexdigest(), b64encode(digest.digest()).decode()):
                raise InvalidMedia("Downloaded media checksum did not match.")
            validate_content(path, mime, ffprobe=storage.ffprobe)
        except InvalidMedia:
            storage.quarantine(path, attachment_id=attachment.id)
            raise
        filename = safe_filename(attachment.filename, mime)
        path.replace(storage.path(attachment.id))
    attachment.mime_type = mime
    attachment.file_size = size
    attachment.filename = filename
    attachment.storage_path = attachment.id.hex
