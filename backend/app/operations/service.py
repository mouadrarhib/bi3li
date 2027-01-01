from datetime import UTC, datetime
from os import environ
from urllib.error import URLError
from urllib.request import urlopen

from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.commercial.models import PROJECTION_FORMAT
from app.commercial.models import CommercialProjection as Projection
from app.conversations.models import Conversation, Message, MessageAttachment
from app.core.config import ASRAutomationSettings, ASRSettings, MediaSettings
from app.customer_intelligence.models import IntelligenceJob
from app.notifications.models import CommercialNotification
from app.operations.config import GIB, OperationsSettings
from app.operations.models import SendReview
from app.operations.schemas import Check, SendRow, State, Status
from app.operations.storage import (
    RECOMMENDED_FREE_BYTES,
    DiskSpace,
    filesystem_space,
    host_filesystems,
)
from app.operations.telemetry import heartbeat_age, storage_failure_age, webhook_counts
from app.reply_suggestions.models import ReplyPreparation
from app.transcription.models import MessageTranscription
from app.whatsapp.gowa_config import GoWASettings
from app.whatsapp.media import MediaStorage

from .queries import active_hold, unknown_sends, unreviewed_count

PAGE_SIZE = 25


def media_problems(db: Session, storage: MediaStorage) -> tuple[int, int]:
    checked = missing = 0
    for row in db.execute(select(
        MessageAttachment.id, MessageAttachment.storage_path, MessageAttachment.file_size,
    ).where(MessageAttachment.storage_path.is_not(None))).yield_per(250):
        checked += 1
        try:
            path = storage.path(row.id)
            if (row.storage_path != row.id.hex or path.is_symlink() or not path.is_file()
                or path.stat().st_size != row.file_size):
                missing += 1
        except OSError:
            missing += 1
    return checked, missing


def _queue(db: Session, name: str, timestamp, condition, age_limit: int, *, enabled: bool = True) -> Check:
    if not enabled:
        return Check(name=name, state="disabled", detail="Worker disabled")
    count, oldest = db.execute(select(func.count(), func.min(timestamp)).where(condition)).one()
    age = max(0, int((datetime.now(UTC) - oldest).total_seconds())) if oldest else 0
    return Check(
        name=name, state="warning" if age > age_limit else "ok",
        detail=f"{count} outstanding · oldest {age}s",
    )


def _disk_check(
    name: str, space: DiskSpace | None, settings: OperationsSettings, *, pauses_work: bool,
) -> Check:
    if space is None:
        return Check(name=name, state="unavailable", detail="No current disk measurement")
    detail = f"{space.used_percent:.1f}% used"
    if space.available_bytes is not None:
        detail += f" · {space.available_bytes / GIB:.1f} GiB available"
        if space.available_bytes < RECOMMENDED_FREE_BYTES:
            detail += f" · {RECOMMENDED_FREE_BYTES // GIB} GiB recommended"
    else:
        detail += " · Available bytes not reported by host probe"
    state: State = "ok"
    if space.is_critical(settings):
        state = "critical"
        detail += " · Below critical free-space limit"
        if pauses_work:
            detail += "; new bulk work and automatic media downloads are paused"
    elif 100 - space.used_percent < settings.disk_min_free_percent:
        state = "warning"
        detail += f" · Below {settings.disk_min_free_percent}% free-space warning"
    return Check(name=name, state=state, detail=detail)


def infrastructure(db: Session, settings: OperationsSettings) -> list[Check]:
    host_disks = host_filesystems(settings)
    checks = [
        Check(name="API", state="ok", detail="Responding"),
        Check(name="PostgreSQL", state="ok", detail="Operational database responding"),
        _disk_check("Media filesystem", filesystem_space(MediaSettings().directory), settings, pauses_work=True),
        _disk_check("PostgreSQL filesystem", host_disks.get("db"), settings, pauses_work=True),
        _disk_check("Backup repository filesystem", host_disks.get("backup"), settings, pauses_work=False),
    ]
    if settings.local_protection_unverified:
        checks.extend([
            Check(name="Local encryption at rest", state="warning",
                  detail="Encryption of live Docker storage has not been verified."),
            Check(name="Independent backup recovery", state="warning",
                  detail="The local backup is on the same drive. An independent restore has not been verified."),
        ])
    database_failure_age = storage_failure_age("database", settings.directory)
    for name, failure_age in (
        ("Database writes", database_failure_age),
        ("Media storage writes", storage_failure_age("media", settings.directory)),
    ):
        if failure_age is not None:
            checks.append(Check(
                name=name, state="critical" if failure_age <= 900 else "warning",
                detail=f"Last observed storage failure {int(failure_age)}s ago",
            ))

    counts = webhook_counts()
    failures = counts.get("persistence_failed", 0)
    last_failure = heartbeat_age(settings.directory / "webhook-failure.pulse") if settings.directory else None
    if last_failure is None and failures:
        last_failure = database_failure_age
    recent_failure = last_failure is not None and last_failure <= 900
    failure_note = f" · last persistence failure {int(last_failure)}s ago" if last_failure is not None else ""
    checks.append(Check(name="Webhook intake", state="critical" if recent_failure else "ok", detail=(
        f"{counts.get('accepted', 0)} accepted · {counts.get('rejected', 0)} rejected · "
        f"{failures} persistence failures in this process{failure_note}"
    )))
    automatic = ASRAutomationSettings().auto_transcribe
    deepseek = environ.get("DEEPSEEK_ENABLED", "").lower() == "true"
    try:
        gowa = GoWASettings()
        gowa_intake = gowa.enabled and bool(gowa.devices)
    except (SettingsError, ValidationError):
        gowa_intake = False
    if automatic:
        try:
            with urlopen(f"{str(ASRSettings().base_url).rstrip('/')}/health", timeout=2) as result:
                asr_ready = result.status == 200
        except (OSError, URLError, ValueError):
            asr_ready = False
        checks.append(Check(name="ASR", state="ok" if asr_ready else "unavailable",
                            detail="Model ready" if asr_ready else "Private ASR probe failed"))
    else:
        checks.append(Check(name="ASR", state="disabled", detail="Automatic transcription disabled"))

    if settings.directory is not None:
        for name, file, age_limit, enabled in (
            ("Commercial worker", "commercial.pulse", 60, True),
            ("Notification worker", "notifications.pulse", 60, True),
            ("WebSocket relay", "event-relay.pulse", 60, True),
            ("Media worker", "media.pulse", 150, gowa_intake or bool(environ.get("META_WABA_ID"))),
            ("Transcription worker", "transcription.pulse", 345, automatic),
            ("Dossier worker", "dossier.pulse", 180, deepseek),
            ("Reply worker 1", "reply-0.pulse", 180, deepseek),
            ("Reply worker 2", "reply-1.pulse", 180, deepseek),
            ("Database base backup", "base-backup.ok", settings.backup_max_age_hours * 3600, True),
            ("Private media backup", "media-backup.ok", settings.backup_max_age_hours * 3600, True),
            ("WAL archive", "wal-archive.ok", settings.wal_max_age_minutes * 60, True),
            ("Required configuration backup", "config-backup.ok", settings.backup_max_age_hours * 3600, True),
        ):
            age = heartbeat_age(settings.directory / file) if enabled else None
            if not enabled:
                check = Check(name=name, state="disabled", detail="Not configured")
            elif age is None:
                check = Check(name=name, state="unavailable", detail="No successful observation")
            else:
                check = Check(name=name, state="warning" if age > age_limit else "ok",
                              detail=f"Last success {int(age)}s ago")
            checks.append(check)

    age = settings.queue_max_age_seconds
    now = datetime.now(UTC)
    checks.extend((
        _queue(db, "Media download queue", MessageAttachment.created_at,
               MessageAttachment.download_after.is_not(None), age),
        _queue(db, "Transcription queue", MessageTranscription.created_at,
               MessageTranscription.available_at.is_not(None), age),
        _queue(db, "Dossier work due", IntelligenceJob.available_at,
               IntelligenceJob.available_at <= now, age, enabled=deepseek),
        _queue(db, "Reply work due", ReplyPreparation.available_at,
               ReplyPreparation.available_at <= now, age, enabled=deepseek),
        _queue(db, "Unpublished due notifications", CommercialNotification.scheduled_for,
               CommercialNotification.active & CommercialNotification.published_at.is_(None)
               & (CommercialNotification.scheduled_for <= now), age),
    ))
    stale = db.scalar(select(func.count()).select_from(
        Conversation
    ).outerjoin(Projection, (Conversation.user_id == Projection.user_id)
                & (Conversation.id == Projection.conversation_id)).where(or_(
        Projection.format.is_distinct_from(PROJECTION_FORMAT),
        Projection.built_generation.is_distinct_from(Projection.generation),
    )))
    checks.append(Check(name="Commercial projections", state="warning" if stale else "ok",
                        detail=f"{stale} stale or missing"))
    for name, table, condition in (
        ("Failed transcriptions", MessageTranscription, MessageTranscription.status == "failed"),
        ("Failed dossier jobs", IntelligenceJob,
         IntelligenceJob.last_error.is_not(None) & IntelligenceJob.available_at.is_(None)),
        ("Failed reply preparations", ReplyPreparation, ReplyPreparation.status == "failed"),
        ("Unavailable media downloads", MessageAttachment,
         MessageAttachment.download_after.is_(None) & MessageAttachment.storage_path.is_(None)
         & (MessageAttachment.download_attempts > 0)),
    ):
        count = db.scalar(select(func.count()).select_from(table).where(condition))
        checks.append(Check(name=name, state="warning" if count else "ok", detail=f"{count} recorded"))
    return checks


def read_status(db: Session, settings: OperationsSettings, *, page: int = 1) -> Status:
    hold = active_hold(db)
    paused = hold is not None and hold.approved_at is None
    stmt = unknown_sends(all_pending=paused).order_by(
        SendReview.message_id.is_not(None), Message.created_at.desc(), Message.id.desc()
    ).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)
    rows = db.execute(stmt).all()
    return Status(
        checks=infrastructure(db, settings),
        recovery_hold=paused,
        unknown_unreviewed=unreviewed_count(db, all_pending=paused),
        sends=[
            SendRow(message_id=message.id, conversation_id=message.conversation_id,
                    created_at=message.created_at, status=message.status,
                    disposition=review.disposition if review else None)
            for message, review in rows[:PAGE_SIZE]
        ],
        has_more_sends=len(rows) > PAGE_SIZE,
    )
