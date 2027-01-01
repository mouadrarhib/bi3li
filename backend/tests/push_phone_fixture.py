"""Create synthetic notices for manually testing an installed phone on a private origin."""

import argparse
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, text

from app.assistance.models import AssistanceTrigger, ConversationAssistance
from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message
from app.core.config import DatabaseSettings
from app.db.session import get_session_factory
from app.realtime.schemas import MessageEvent, MessageEventData
from app.realtime.service import event_transaction
from app.reply_suggestions import models as reply_models  # noqa: F401
from app.whatsapp.models import WhatsAppAccount


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner_email")
    parser.add_argument("kind", choices=("message", "assistance"))
    args = parser.parse_args()
    if DatabaseSettings().name != "bi3li_push_acceptance":
        parser.error("Use a fresh, isolated database named bi3li_push_acceptance.")

    with get_session_factory()() as db, event_transaction(db) as events:
        if db.scalar(text("SELECT current_database()")) != "bi3li_push_acceptance":
            parser.error("Refusing to write to this database.")
        owner = db.scalar(select(User).where(User.email == args.owner_email.strip().lower()))
        if owner is None:
            parser.error("Create and sign in with the synthetic owner first.")
        owner_id = owner.id
        phone_id = f"push-fixture-{owner_id.hex}"
        account = db.scalar(select(WhatsAppAccount).where(
            WhatsAppAccount.user_id == owner_id, WhatsAppAccount.phone_number_id == phone_id,
        ))
        if account is None:
            account = WhatsAppAccount(
                user_id=owner_id, phone_number_id=phone_id, waba_id="push-fixture",
                phone_number="12025550100", display_name="Push acceptance fixture",
            )
            db.add(account)
        contact = db.scalar(select(Contact).where(
            Contact.user_id == owner_id, Contact.whatsapp_id == "12025550103",
        ))
        if contact is None:
            contact = Contact(
                user_id=owner_id, whatsapp_id="12025550103", phone_number="12025550103",
                profile_name="Mock Customer",
            )
            db.add(contact)
        db.flush()
        conversation = db.scalar(select(Conversation).where(
            Conversation.user_id == owner_id, Conversation.whatsapp_account_id == account.id,
            Conversation.contact_id == contact.id,
        ))
        if conversation is None:
            conversation = Conversation(
                user_id=owner_id, whatsapp_account_id=account.id, contact_id=contact.id,
            )
            db.add(conversation)
            db.flush()
        thread = conversation.id
        now = datetime.now(UTC)
        message_id = uuid4()
        conversation.last_message_at = now
        conversation.unread_count += 1
        db.add(Message(
            id=message_id, user_id=owner_id, conversation_id=thread, direction="inbound",
            message_type="text", content=f"Synthetic phone acceptance fixture: {args.kind}",
            status="received", message_timestamp=now,
        ))
        if args.kind == "message":
            events.append((owner_id, MessageEvent(
                type="message.received", data=MessageEventData(
                    message_id=message_id, conversation_id=thread, status="received",
                ),
            )))
        else:
            assistance = db.get(ConversationAssistance, (owner_id, thread))
            if assistance is not None and assistance.resolved_at is None:
                parser.error("Resolve the previous synthetic assistance episode before testing again.")
            revision = 1 if assistance is None else assistance.revision + 1
            if assistance is None:
                assistance = ConversationAssistance(user_id=owner_id, conversation_id=thread)
                db.add(assistance)
            assistance.revision = assistance.opened_revision = revision
            assistance.opened_at = now
            assistance.resolved_at = assistance.resolved_by = None
            db.flush()
            db.add(AssistanceTrigger(
                user_id=owner_id, conversation_id=thread, message_id=message_id,
                reason="salesperson_review", revision=revision, created_at=now,
            ))
    print(f"Created synthetic {args.kind} fixture for conversation {thread}.")


if __name__ == "__main__":
    main()
