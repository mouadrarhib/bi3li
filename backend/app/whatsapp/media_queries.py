from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.auth.models import User
from app.conversations.models import Conversation, Message, MessageAttachment
from app.whatsapp.models import WhatsAppAccount


def owned_attachment(
    db: Session, *, user_id: UUID, attachment_id: UUID
) -> MessageAttachment | None:
    return db.scalar(
        select(MessageAttachment).where(
            MessageAttachment.user_id == user_id,
            MessageAttachment.id == attachment_id,
        )
    )


def claim_download(
    db: Session,
    *,
    now: datetime,
    waba_id: str | None = None,
    phone_number_id: str | None = None,
    gowa_slots: tuple[str, ...] = (),
) -> tuple[MessageAttachment, Message] | None:
    statement = (
        select(MessageAttachment, Message)
        .join(
            Message,
            and_(
                Message.id == MessageAttachment.message_id,
                Message.user_id == MessageAttachment.user_id,
            ),
        )
        .join(
            Conversation,
            and_(
                Conversation.id == Message.conversation_id,
                Conversation.user_id == Message.user_id,
            ),
        )
        .join(
            WhatsAppAccount,
            and_(
                WhatsAppAccount.id == Conversation.whatsapp_account_id,
                WhatsAppAccount.user_id == Conversation.user_id,
            ),
        )
        .join(User, User.id == WhatsAppAccount.user_id)
        .where(
            MessageAttachment.download_after <= now,
            WhatsAppAccount.is_active.is_(True),
            User.is_active.is_(True),
        )
        .order_by(MessageAttachment.download_after, MessageAttachment.id)
        .limit(1)
        .with_for_update(of=MessageAttachment, skip_locked=True)
    )
    if gowa_slots:
        statement = statement.where(
            WhatsAppAccount.provider == "gowa",
            WhatsAppAccount.phone_number_id.in_([f"gowa:{slot}" for slot in gowa_slots]),
        )
    else:
        statement = statement.where(
            Message.direction == "inbound",
            WhatsAppAccount.provider == "meta",
            WhatsAppAccount.waba_id == waba_id,
            WhatsAppAccount.phone_number_id == phone_number_id,
        )
    return db.execute(statement).tuples().one_or_none()


def attachment_account(db: Session, message: Message) -> WhatsAppAccount | None:
    return db.scalar(select(WhatsAppAccount).join(
        Conversation, Conversation.whatsapp_account_id == WhatsAppAccount.id,
    ).where(
        WhatsAppAccount.user_id == message.user_id, Conversation.user_id == message.user_id,
        Conversation.id == message.conversation_id, WhatsAppAccount.is_active.is_(True),
    ))
