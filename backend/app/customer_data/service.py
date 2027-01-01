from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import ColumnElement, Table, delete, func, inspect, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai_admin import models as ai_admin_models  # noqa: F401
from app.assistance import models as assistance_models  # noqa: F401
from app.commercial import models as commercial_models  # noqa: F401
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment, MessageStatus
from app.customer_data.models import ErasedDelivery
from app.customer_data.queries import delivery_fingerprint, gowa_erasure_reference
from app.customer_intelligence import models as intelligence_models  # noqa: F401
from app.db.base import Base
from app.labels import models as label_models  # noqa: F401
from app.notifications import models as notification_models  # noqa: F401
from app.notifications import push_models  # noqa: F401
from app.operations import models as operations_models  # noqa: F401
from app.reply_suggestions import models as reply_models  # noqa: F401
from app.resource_library import models as resource_models  # noqa: F401
from app.resource_recommendations import models as recommendation_models  # noqa: F401
from app.transcription import models as transcription_models  # noqa: F401
from app.whatsapp.media import MediaStorage

# Child-first. This explicit scope excludes business catalog, operator accounts, and credentials.
CONVERSATION_TABLES = (
    "conversation_assistance_triggers", "conversation_assistance_resolutions",
    "conversation_assistance", "customer_intelligence_operations", "customer_intelligence_entries",
    "customer_intelligence_jobs", "resource_recommendation_reviews", "reply_preparations",
    "message_resource_items", "conversation_resource_vehicles", "automatic_send_activity",
    "push_deliveries", "commercial_notifications",
)


class Subject(NamedTuple):
    owner: UUID
    contact: UUID


class Scope(NamedTuple):
    table: Table
    where: ColumnElement[bool]


def subject_scopes(subject: Subject) -> Iterator[Scope]:
    tables = Base.metadata.tables
    contact = Contact.__table__
    conversation = Conversation.__table__
    message = Message.__table__
    conversation_filter = (
        (conversation.c.user_id == subject.owner) & (conversation.c.contact_id == subject.contact)
    )
    conversations = select(conversation.c.id).where(conversation_filter)
    message_filter = (message.c.user_id == subject.owner) & (
        message.c.conversation_id.in_(conversations)
    )
    messages = select(message.c.id).where(message_filter)
    attachment = MessageAttachment.__table__
    attachments = select(attachment.c.id).where(
        attachment.c.user_id == subject.owner, attachment.c.message_id.in_(messages)
    )

    # Delete the source ledger first. Its triggers may invalidate a projection again.
    for name in CONVERSATION_TABLES:
        table = tables[name]
        yield Scope(table, (table.c.user_id == subject.owner) & (
            table.c.conversation_id.in_(conversations)
        ))
    transcript = tables["message_transcriptions"]
    yield Scope(transcript, (transcript.c.user_id == subject.owner) & (
        transcript.c.attachment_id.in_(attachments)
    ))
    for table in (MessageStatus.__table__, attachment):
        yield Scope(table, (table.c.user_id == subject.owner) & table.c.message_id.in_(messages))
    yield Scope(message, message_filter)
    # A message delete may invalidate the projection too; clear it after the inbox.
    projection = tables["commercial_projections"]
    yield Scope(projection, (projection.c.user_id == subject.owner) & (
        projection.c.conversation_id.in_(conversations)
    ))
    yield Scope(conversation, conversation_filter)
    link = tables["contact_labels"]
    yield Scope(link, (link.c.user_id == subject.owner) & (link.c.contact_id == subject.contact))
    aliases = tables["gowa_contact_aliases"]
    yield Scope(aliases, (aliases.c.user_id == subject.owner) & (aliases.c.contact_id == subject.contact))
    yield Scope(contact, (contact.c.user_id == subject.owner) & (contact.c.id == subject.contact))


def expected_schema(db: Session) -> None:
    # Do not silently erase the modern portion of a legacy installation.
    names = set(inspect(db.connection()).get_table_names(schema="public"))
    if names != set(Base.metadata.tables) | {"alembic_version"}:
        raise ValueError("Legacy or unexpected tables require a separate data inventory.")


def subject_rows(db: Session, subject: Subject):
    for table, where in subject_scopes(subject):
        yield table.name, [
            dict(row)
            for row in db.execute(select(table).where(where).order_by(*table.primary_key)).mappings()
        ]


def delivery_fingerprints(rows: dict) -> list[str]:
    accounts = {row["id"]: row["whatsapp_account_id"] for row in rows["conversations"]}
    fingerprints = {
        delivery_fingerprint(accounts[row["conversation_id"]], row["whatsapp_message_id"])
        for row in rows["messages"] if row["direction"] == "inbound" and row["whatsapp_message_id"]
    }
    for row in rows["messages"]:
        gowa = (row.get("provider_metadata") or {}).get("gowa")
        if isinstance(gowa, dict) and isinstance(raw_id := gowa.get("id"), str):
            fingerprints.add(delivery_fingerprint(
                accounts[row["conversation_id"]], gowa_erasure_reference(raw_id)
            ))
    return sorted(fingerprints)


def erase_rows(db: Session, subject: Subject, fingerprints: list[str]) -> None:
    if fingerprints:
        until = datetime.now(UTC) + timedelta(days=8)
        stmt = insert(ErasedDelivery).values([
            {"fingerprint": value, "suppress_until": until} for value in fingerprints
        ])
        db.execute(stmt.on_conflict_do_update(
            index_elements=[ErasedDelivery.fingerprint],
            set_={"suppress_until": func.greatest(ErasedDelivery.suppress_until, until)},
        ))
    for table, where in subject_scopes(subject):
        db.execute(delete(table).where(where))


def subject_files(storage: MediaStorage, file_id: UUID) -> tuple[Path, Path]:
    return storage.path(file_id), storage.root / ".quarantine" / file_id.hex
