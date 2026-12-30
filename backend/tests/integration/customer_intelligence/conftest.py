"""Real, private PostgreSQL cluster. Never use the application's configured database."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

import pytest
from sqlalchemy import func, null, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import User
from app.contacts.models import Contact
from app.conversations.models import Conversation, Message, MessageAttachment
from app.customer_intelligence.models import IntelligenceEntry
from app.customer_intelligence.persistence import PersistentConversationAnalysis
from app.customer_intelligence.schemas import Message as Source
from app.transcription.models import MessageTranscription
from app.whatsapp.models import WhatsAppAccount


@dataclass(frozen=True)
class Inbox:
    sessions: sessionmaker[Session]
    user_id: UUID
    conversation_id: UUID

    def reopen(self):
        return PersistentConversationAnalysis(
            self.sessions, user_id=self.user_id, conversation_id=self.conversation_id
        )

    def stage(self, source: Source) -> UUID:
        """Commit the actual inbox input before passing its independently authored V2 output."""
        mid = uuid5(self.conversation_id, source.source_message_id)
        voice = source.source_part == "voice_transcript"
        with self.sessions.begin() as db:
            if db.get(Message, mid) is None:
                db.add(
                    Message(
                        id=mid,
                        user_id=self.user_id,
                        conversation_id=self.conversation_id,
                        direction="inbound" if source.speaker == "customer" else "outbound",
                        message_type="audio" if voice else "text",
                        content=None if voice else source.text,
                        status="received" if source.speaker == "customer" else "sent",
                        reply_to_id=uuid5(self.conversation_id, source.reply_to)
                        if source.reply_to
                        else None,
                        message_timestamp=datetime.now(UTC),
                    )
                )
                db.flush()
                if voice:
                    audio = MessageAttachment(
                        user_id=self.user_id, message_id=mid, media_type="audio"
                    )
                    db.add(audio)
                    db.flush()
                    db.add(
                        MessageTranscription(
                            user_id=self.user_id,
                            message_id=mid,
                            attachment_id=audio.id,
                            status="completed",
                            model_name="fixture",
                            transcription_text=source.text,
                            available_at=null(),
                        )
                    )
            elif voice:
                current = db.scalar(
                    select(func.max(IntelligenceEntry.revision)).where(
                        IntelligenceEntry.message_id == mid,
                        IntelligenceEntry.source_part == "voice_transcript",
                    )
                )
                if current is not None and source.revision > current:
                    transcript = db.scalars(
                        select(MessageTranscription).where(MessageTranscription.message_id == mid)
                    ).one()
                    transcript.transcription_text = source.text
        return mid

    def submit(self, message, raw):
        mid = self.stage(message)
        result = self.reopen().submit(message, raw, message_id=mid)
        # A different service, session and physical connection must see the committed evidence.
        assert self.reopen().history()[-1] == result
        return result

    @property
    def state(self):
        return self.reopen().state

    def set_manual_city(self, city):
        self.reopen().set_manual_city(city, request_id=uuid4())


@pytest.fixture
def new_inbox(sessions):
    return inbox_factory(sessions)


def inbox_factory(sessions):
    def create(*, conversation_id=None):
        with sessions.begin() as db:
            user = User(email=f"{uuid4().hex}@example.org", full_name="Test", hashed_password="!")
            db.add(user)
            db.flush()
            account = WhatsAppAccount(
                user_id=user.id, phone_number_id=uuid4().hex, phone_number="0", waba_id=uuid4().hex
            )
            contact = Contact(user_id=user.id, whatsapp_id=uuid4().hex, phone_number="0")
            db.add_all([account, contact])
            db.flush()
            conversation = Conversation(
                id=conversation_id or uuid4(),
                user_id=user.id,
                whatsapp_account_id=account.id,
                contact_id=contact.id,
            )
            db.add(conversation)
            db.flush()
            return Inbox(sessions, user.id, conversation.id)

    return create


@pytest.fixture
def analysis(new_inbox):
    return new_inbox()
