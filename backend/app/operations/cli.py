"""Local-only restore initialization, backup telemetry and media integrity audit."""

import argparse
import os
from datetime import UTC, datetime
from json import dump
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import MediaSettings
from app.db.session import get_session_factory
from app.operations.config import operations_settings
from app.operations.service import media_problems, read_status
from app.whatsapp.media import MediaStorage

BACKUP_MARKS = ("base-backup", "media-backup", "wal-archive", "config-backup")


def hold_after_restore() -> None:
    with get_session_factory().begin() as db:
        db.execute(text("""
            INSERT INTO operations_recovery_hold (id, started_at)
            VALUES (1, now())
            ON CONFLICT (id) DO UPDATE SET
                started_at = EXCLUDED.started_at, approved_at = NULL, approved_by = NULL
        """))
        db.execute(text("UPDATE user_sessions SET revoked_at = now() WHERE revoked_at IS NULL"))
        db.execute(text("UPDATE trusted_browsers SET revoked_at = now() WHERE revoked_at IS NULL"))
        db.execute(text("UPDATE login_challenges SET consumed_at = now() WHERE consumed_at IS NULL"))
        db.execute(text("UPDATE recovery_codes SET used_at = now() WHERE used_at IS NULL"))
        db.execute(text("UPDATE users SET auto_send_started_at = NULL, auto_send_recipient = NULL, "
                        "auto_send_gowa_account_id = NULL "
                        "WHERE auto_send_started_at IS NOT NULL OR auto_send_recipient IS NOT NULL"))
        db.execute(text("UPDATE ai_policy SET enabled = false, changed_at = now() WHERE id = 1"))
        db.execute(text("""
            UPDATE commercial_projections SET
                payload = NULL, format = NULL, built_generation = NULL, refresh_after = now()
        """))


def mark_backup(directory: Path, marker: str, at: int | None) -> None:
    if at is not None and not 0 < at <= int(datetime.now(UTC).timestamp()):
        raise ValueError("Invalid backup timestamp.")
    with NamedTemporaryFile(dir=directory, delete=False) as temporary:
        path = Path(temporary.name)
    try:
        if at is not None:
            os.utime(path, (at, at))
        path.replace(directory / f"{marker}.ok")
    finally:
        path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("check")
    actions.add_parser("audit-media")
    restore = actions.add_parser("hold-after-restore")
    restore.add_argument("--confirm-isolated", required=True, action="store_true")
    mark = actions.add_parser("mark-backup")
    mark.add_argument("marker", choices=BACKUP_MARKS)
    mark.add_argument("--at", type=int)
    disk = actions.add_parser("mark-storage")
    disk.add_argument("database_used", choices=range(101), type=int, metavar="0–100")
    disk.add_argument("backup_used", choices=range(101), type=int, metavar="0–100")
    disk.add_argument("--database-available-bytes", type=int)
    disk.add_argument("--backup-available-bytes", type=int)
    args = parser.parse_args()
    settings = operations_settings()

    try:
        if args.action == "hold-after-restore":
            hold_after_restore()
        elif args.action == "mark-backup":
            if settings.directory is None:
                raise ValueError("Set the operational directory.")
            mark_backup(settings.directory, args.marker, args.at)
        elif args.action == "mark-storage":
            if settings.directory is None:
                raise ValueError("Set the operational directory.")
            with NamedTemporaryFile(dir=settings.directory, mode="w", delete=False) as output:
                dump({
                    "db": args.database_used, "backup": args.backup_used,
                    "db_available": args.database_available_bytes,
                    "backup_available": args.backup_available_bytes,
                }, output)
            Path(output.name).replace(settings.directory / "storage-probe.json")
        elif args.action == "check":
            with get_session_factory()() as db:
                status = read_status(db, settings)
            # The shell checks external HTTPS explicitly; this process only queries PostgreSQL.
            status.checks = [check for check in status.checks if check.name != "API"]
            print(status.model_dump_json(indent=2, exclude={"sends"}))
            if (status.recovery_hold or status.unknown_unreviewed
                 or any(check.state in ("warning", "critical", "unavailable") for check in status.checks)):
                raise SystemExit(1)
        else:
            media = MediaSettings()
            with get_session_factory()() as db:
                total, missing = media_problems(db, MediaStorage(media.directory, policy=media))
            print(f"Attachments checked: {total}; missing or invalid: {missing}")
            if missing:
                raise SystemExit(1)
    except (SQLAlchemyError, OSError, ValueError):
        raise SystemExit("Operational command failed; check database, media and configuration.") from None


if __name__ == "__main__":
    main()
