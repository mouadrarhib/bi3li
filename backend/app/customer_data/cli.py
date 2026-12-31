"""Private, operator-only export, retention preview and explicit erasure."""

import argparse
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Annotated, BinaryIO
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, Field, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.conversations.models import Conversation, Message, MessageAttachment
from app.core.config import ENV_FILE, MediaSettings
from app.customer_data.service import (
    Subject,
    delivery_fingerprints,
    erase_rows,
    expected_schema,
    subject_files,
    subject_rows,
)
from app.db.session import get_session_factory
from app.whatsapp.media import MediaStorage


class RetentionSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BI3LI_RETENTION_", env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    message_days: int = Field(default=180, ge=8)
    media_days: int = Field(default=90, ge=8)
    quarantine_days: int = Field(default=7, ge=1)
    backup_days: int = Field(default=30, ge=1)
    allow_erasure: bool = False


class ErasurePlan(BaseModel):
    owner: UUID
    contact: UUID
    snapshot: str = Field(pattern=r"^[0-9a-f]{64}$")
    attachments: list[UUID]
    fingerprints: list[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]]
    counts: dict[str, int]


def json_bytes(data: object) -> bytes:
    return json.dumps(data, default=str, sort_keys=True, ensure_ascii=False).encode()


@contextmanager
def new_private_file(path: Path) -> Iterator[BinaryIO]:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        yield file


def make_plan(subject: Subject, rows: dict) -> ErasurePlan:
    return ErasurePlan(
        owner=subject.owner, contact=subject.contact,
        snapshot=sha256(json_bytes(rows)).hexdigest(),
        attachments=[row["id"] for row in rows["message_attachments"]],
        fingerprints=delivery_fingerprints(rows),
        counts={name: len(values) for name, values in rows.items()},
    )


def export_subject(output: Path, subject: Subject, storage: MediaStorage, *, plan_only: bool) -> None:
    with get_session_factory()() as db, db.begin():
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        expected_schema(db)
        rows = dict(subject_rows(db, subject))
        if not rows["contacts"]:
            raise ValueError("No customer matched the supplied owner and contact.")
        plan = make_plan(subject, rows)
        with new_private_file(output) as file:
            if plan_only:
                file.write(plan.model_dump_json(indent=2).encode())
                return
            with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
                missing = []
                for attachment in rows["message_attachments"]:
                    file_id = attachment["id"]
                    if (attachment["storage_path"] == file_id.hex
                        and storage.available_file(file_id, attachment["mime_type"])):
                        archive.write(storage.path(file_id), arcname=f"media/{file_id.hex}")
                    else:
                        missing.append(str(file_id))
                archive.writestr("customer.json", json_bytes(rows))
                archive.writestr("unavailable-media.json", json_bytes(missing))


def apply_erasure(args: argparse.Namespace, settings: RetentionSettings, storage: MediaStorage) -> None:
    if not settings.allow_erasure or not args.confirm:
        raise ValueError("Erasure requires BI3LI_RETENTION_ALLOW_ERASURE=true and --confirm.")
    plan = ErasurePlan.model_validate_json(args.plan.read_bytes())
    subject = Subject(plan.owner, plan.contact)
    attachments = set(plan.attachments)
    with get_session_factory()() as db, db.begin():
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("LOCK TABLE contacts, conversations, messages IN SHARE ROW EXCLUSIVE MODE"))
        expected_schema(db)
        rows = dict(subject_rows(db, subject))
        current = make_plan(subject, rows)
        if rows["contacts"] and not args.reconcile_restored and current.snapshot != plan.snapshot:
            raise ValueError("Customer data changed; prepare and approve a fresh plan.")
        if not set(current.attachments) <= attachments:
            raise ValueError("Additional media requires a fresh approved plan before reconciliation.")
        erase_rows(db, subject, sorted(set(plan.fingerprints + current.fingerprints)))
        still_referenced = db.scalar(
            select(MessageAttachment.id).where(MessageAttachment.id.in_(attachments)).limit(1)
        )
        if still_referenced is not None:
            raise ValueError("The manifest references another live attachment.")
    # Apply only after a successful commit. Reapplying the private manifest retries files safely.
    for attachment_id in attachments:
        for path in subject_files(storage, attachment_id):
            path.unlink(missing_ok=True)


def preview_retention(settings: RetentionSettings, storage: MediaStorage) -> dict:
    now = datetime.now(UTC)
    with get_session_factory()() as db, db.begin():
        db.execute(text("SET TRANSACTION READ ONLY"))
        messages = db.scalar(select(func.count()).select_from(Message).where(
            Message.message_timestamp < now - timedelta(days=settings.message_days)
        ))
        media = db.scalar(select(func.count()).select_from(MessageAttachment).where(
            MessageAttachment.storage_path.is_not(None),
            MessageAttachment.created_at < now - timedelta(days=settings.media_days),
        ))
        inactive = db.scalar(select(func.count()).select_from(Conversation).where(
            func.coalesce(Conversation.last_message_at, Conversation.created_at)
            < now - timedelta(days=settings.message_days)
        ))
    quarantine = storage.root / ".quarantine"
    old_quarantine = sum(
        item.stat().st_mtime < (now - timedelta(days=settings.quarantine_days)).timestamp()
        for item in quarantine.iterdir() if item.is_file() and not item.is_symlink()
    ) if quarantine.is_dir() else 0
    return {
        "messages_due_for_review": messages, "media_due_for_review": media,
        "inactive_conversations": inactive, "quarantine_due_for_review": old_quarantine,
        "backup_retention_days_target": settings.backup_days,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("export", "plan-erasure"):
        action = commands.add_parser(name)
        action.add_argument("--owner", required=True, type=UUID)
        action.add_argument("--contact", required=True, type=UUID)
        action.add_argument("--output", required=True, type=Path)
    commands.add_parser("preview-retention")
    erase = commands.add_parser("apply-erasure")
    erase.add_argument("--plan", required=True, type=Path)
    erase.add_argument("--confirm", action="store_true")
    erase.add_argument("--reconcile-restored", action="store_true")
    args = parser.parse_args()

    try:
        settings = RetentionSettings()
        media = MediaSettings()
        storage = MediaStorage(media.directory, policy=media)
        if args.action in ("export", "plan-erasure"):
            export_subject(
                args.output, Subject(args.owner, args.contact), storage,
                plan_only=args.action == "plan-erasure",
            )
        elif args.action == "apply-erasure":
            apply_erasure(args, settings, storage)
        else:
            print(json.dumps(preview_retention(settings, storage), indent=2))
    except (ValueError, OSError, SQLAlchemyError):
        raise SystemExit("Customer data operation refused or incomplete; check scope, storage and approval.") from None


if __name__ == "__main__":
    main()
