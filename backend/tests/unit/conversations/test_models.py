import pytest
from sqlalchemy import Table, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB, dialect
from sqlalchemy.schema import CreateIndex

from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment, MessageStatus
from app.whatsapp.models import WhatsAppAccount


@pytest.mark.parametrize(
    ("table", "name", "columns", "targets"),
    [
        (
            Conversation.__table__,
            "fk_conversations_owner_account",
            ["user_id", "whatsapp_account_id"],
            ["whatsapp_accounts.user_id", "whatsapp_accounts.id"],
        ),
        (
            Conversation.__table__,
            "fk_conversations_owner_contact",
            ["user_id", "contact_id"],
            ["contacts.user_id", "contacts.id"],
        ),
        (
            Message.__table__,
            "fk_messages_owner_conversation",
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
        ),
        (
            Message.__table__,
            "fk_messages_owner_conversation_reply",
            ["user_id", "conversation_id", "reply_to_id"],
            ["messages.user_id", "messages.conversation_id", "messages.id"],
        ),
        (
            MessageStatus.__table__,
            "fk_message_statuses_owner_message",
            ["user_id", "message_id"],
            ["messages.user_id", "messages.id"],
        ),
        (
            MessageAttachment.__table__,
            "fk_message_attachments_owner_message",
            ["user_id", "message_id"],
            ["messages.user_id", "messages.id"],
        ),
    ],
)
def test_relationships_include_owner_in_foreign_key(
    table: Table, name: str, columns: list[str], targets: list[str]
) -> None:
    constraint = next(key for key in table.foreign_key_constraints if key.name == name)

    assert constraint.column_keys == columns
    assert [element.target_fullname for element in constraint.elements] == targets


@pytest.mark.parametrize(
    ("table", "identity"),
    [
        (WhatsAppAccount.__table__, ("phone_number_id",)),
        (Contact.__table__, ("user_id", "whatsapp_id")),
        (Conversation.__table__, ("whatsapp_account_id", "contact_id")),
        (Message.__table__, ("whatsapp_message_id",)),
    ],
)
def test_provider_and_conversation_identities_are_unique(
    table: Table, identity: tuple[str, ...]
) -> None:
    unique_keys = {
        tuple(constraint.columns.keys())
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }

    assert identity in unique_keys
    assert ("user_id",) not in unique_keys


@pytest.mark.parametrize(
    "table",
    [
        WhatsAppAccount.__table__,
        Contact.__table__,
        Conversation.__table__,
        Message.__table__,
        MessageStatus.__table__,
        MessageAttachment.__table__,
    ],
)
def test_models_use_uuid_ids_and_timezone_aware_timestamps(table: Table) -> None:
    assert list(table.primary_key.columns.keys()) == ["id"]
    assert isinstance(table.c.id.type, Uuid)
    assert table.c.created_at.type.timezone


def test_message_metadata_and_optional_provider_id() -> None:
    assert Message.__table__.c.whatsapp_message_id.nullable
    assert Message.__table__.c.reply_to_id.nullable
    assert isinstance(Message.__table__.c.provider_metadata.type, JSONB)
    assert Message.__table__.c.message_timestamp.type.timezone
    assert MessageStatus.__table__.c.event_timestamp.type.timezone
    assert Conversation.__table__.c.last_message_at.type.timezone


@pytest.mark.parametrize(
    ("table", "name", "columns"),
    [
        (
            Conversation.__table__,
            "ix_conversations_owner_recent",
            "(user_id, last_message_at DESC NULLS LAST, id DESC)",
        ),
        (
            Message.__table__,
            "ix_messages_conversation_recent",
            "(user_id, conversation_id, message_timestamp DESC, id DESC)",
        ),
    ],
)
def test_sort_indexes_match_query_order(table: Table, name: str, columns: str) -> None:
    index = next(index for index in table.indexes if index.name == name)

    assert str(CreateIndex(index).compile(dialect=dialect())).endswith(columns)
