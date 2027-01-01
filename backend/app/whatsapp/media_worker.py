import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from logging import getLogger
from os import O_DIRECTORY, O_RDONLY, close, fsync
from os import open as open_fd

from fastapi import FastAPI
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.conversations.models import Message, MessageAttachment
from app.core.config import MediaSettings, WhatsAppSettings
from app.db.session import get_session_factory
from app.operations.storage import storage_is_critical
from app.operations.telemetry import Heartbeat, record_storage_failure
from app.realtime.schemas import ConversationEvent, ConversationEventData
from app.realtime.service import event_transaction
from app.transcription.queries import enqueue_transcription
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient
from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import (
    InvalidMedia,
    MediaQuotaExceeded,
    MediaStorage,
    get_format,
    mime_base,
    safe_filename,
    validate_content,
)
from app.whatsapp.media_queries import attachment_account, claim_download
from app.whatsapp.provider import MediaProvider
from app.whatsapp.schemas import ResolvedMedia

MAX_ATTEMPTS = 5
logger = getLogger(__name__)


def _run_job(
    client: WhatsAppCloudClient | None,
    settings: WhatsAppSettings | None,
    storage: MediaStorage,
    auto_transcribe: bool,
    gowa: GoWASettings | None = None,
) -> bool:
    factory = get_session_factory()
    with factory() as db:
        worked = False
        if client is not None and settings is not None:
            worked = download_next(db, client, settings, storage, auto_transcribe=auto_transcribe)
        if gowa is not None:
            return download_next(db, None, None, storage, auto_transcribe=auto_transcribe, gowa=gowa) or worked
        return worked


async def _run_worker(
    stop: asyncio.Event, settings: WhatsAppSettings | None, storage: MediaStorage,
    auto_transcribe: bool, gowa: GoWASettings | None,
) -> None:
    heartbeat = Heartbeat("media")
    with (WhatsAppCloudClient(settings) if settings is not None else nullcontext()) as client:
        while not stop.is_set():
            try:
                worked = await asyncio.to_thread(
                    _run_job, client, settings, storage, auto_transcribe, gowa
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
    except (ValidationError, SettingsError):
        settings = None
    try:
        config = GoWASettings()
        gowa = config if config.enabled and config.devices else None
    except (ValidationError, SettingsError):
        gowa = None
    if settings is None and gowa is None:
        yield
        return
    try:
        media_settings = MediaSettings()
        storage = MediaStorage(
            media_settings.directory, ffprobe=media_settings.ffprobe, policy=media_settings
        )
    except (ValidationError, OSError, RuntimeError):
        yield
        return
    stop = asyncio.Event()
    task = asyncio.create_task(_run_worker(stop, settings, storage, auto_transcribe, gowa))
    try:
        yield
    finally:
        stop.set()
        await task


def download_next(
    db: Session,
    client: WhatsAppCloudClient | None,
    settings: WhatsAppSettings | None,
    storage: MediaStorage,
    *,
    auto_transcribe: bool = False,
    gowa: GoWASettings | None = None,
) -> bool:
    if storage_is_critical(media_root=storage.root):
        return False
    with event_transaction(db) as events:
        if gowa is None:
            assert settings is not None
            selection = {"waba_id": settings.waba_id, "phone_number_id": settings.phone_number_id}
        else:
            selection = {"gowa_slots": tuple(gowa.devices)}
            if not selection["gowa_slots"]:
                return False
        job = claim_download(
            db, now=datetime.now(UTC), **selection,
        )
        if job is None:
            return False
        attachment, message = job
        attachment.download_attempts += 1
        try:
            if gowa is None:
                assert client is not None
                _download(client, storage, attachment)
            else:
                _download_gowa(db, gowa, storage, attachment, message)
        except OSError as exc:
            if not isinstance(exc, (MediaQuotaExceeded, BlockingIOError)):
                record_storage_failure("media")
            attachment.download_attempts -= 1
            attachment.download_after = datetime.now(UTC) + timedelta(minutes=5)
            return True
        except (WhatsAppAPIError, GoWAConnectionError):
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
                and not message.is_historical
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
    _store_download(client, storage, attachment, client.media_location(attachment.media_id))


def _download_gowa(
    db: Session, settings: GoWASettings, storage: MediaStorage, attachment: MessageAttachment,
    message: Message,
) -> None:
    metadata = message.provider_metadata or {}
    details = metadata.get("gowa")
    media = metadata.get("media")
    if not isinstance(details, dict) or not isinstance(media, dict) or not attachment.mime_type:
        raise InvalidMedia("Missing authenticated GoWA media metadata.")
    raw_id, chat, size = (details.get(field) for field in ("id", "chat", "size"))
    digest = media.get("sha256")
    mime = mime_base(attachment.mime_type)
    spec = get_format(mime)
    if (
        not isinstance(raw_id, str) or not isinstance(chat, str) or raw_id != attachment.media_id
        or not isinstance(digest, str) or type(size) is not int or not 0 < size <= spec.limit
        or spec.type != attachment.media_type or not storage.allows(mime)
    ):
        raise InvalidMedia("Invalid GoWA media metadata.")
    if size > storage.remaining_capacity():
        raise MediaQuotaExceeded("Private media capacity reached.")
    account = attachment_account(db, message)
    if account is None or account.provider != "gowa" or not account.gowa_jid:
        raise InvalidMedia("GoWA media account is unavailable.")
    slot = account.phone_number_id.removeprefix("gowa:")
    device = settings.devices.get(slot)
    if device is None:
        raise GoWAConnectionError
    with GoWAClient(settings.base_url, slot, device, jid=account.gowa_jid) as client:
        location = client.media_location(
            raw_id, chat, media_type=attachment.media_type, mime=mime, size=size, digest=digest,
        )
        _store_download(client, storage, attachment, location)


def _store_download(
    client: MediaProvider, storage: MediaStorage, attachment: MessageAttachment,
    location: ResolvedMedia,
) -> None:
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
                output.flush()
                fsync(output.fileno())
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
        # Commit the directory entry before PostgreSQL marks the attachment ready.
        directory = open_fd(storage.root, O_RDONLY | O_DIRECTORY)
        try:
            fsync(directory)
        finally:
            close(directory)
    attachment.mime_type = mime
    attachment.file_size = size
    attachment.filename = filename
    attachment.storage_path = attachment.id.hex
