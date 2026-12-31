from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth.models import User
from app.whatsapp.models import WhatsAppAccount


def list_whatsapp_accounts(db: Session, *, user_id: UUID) -> Sequence[WhatsAppAccount]:
    return db.scalars(
        select(WhatsAppAccount)
        .where(WhatsAppAccount.user_id == user_id)
        .order_by(WhatsAppAccount.created_at, WhatsAppAccount.id)
    ).all()


def get_whatsapp_account(db: Session, *, user_id: UUID, account_id: UUID) -> WhatsAppAccount | None:
    return db.scalar(
        select(WhatsAppAccount).where(
            WhatsAppAccount.user_id == user_id, WhatsAppAccount.id == account_id
        )
    )


def resolve_webhook_account(
    db: Session, *, waba_id: str, phone_number_id: str
) -> WhatsAppAccount | None:
    return db.scalar(
        select(WhatsAppAccount)
        .join(User, User.id == WhatsAppAccount.user_id)
        .where(
            WhatsAppAccount.provider == "meta",
            WhatsAppAccount.waba_id == waba_id,
            WhatsAppAccount.phone_number_id == phone_number_id,
            WhatsAppAccount.is_active.is_(True),
            User.is_active.is_(True),
        )
    )


def insert_whatsapp_account(
    db: Session, *, user_id: UUID, waba_id: str, phone_number_id: str, phone_number: str
) -> bool:
    statement = (
        insert(WhatsAppAccount)
        .values(
            user_id=user_id,
            waba_id=waba_id,
            phone_number_id=phone_number_id,
            phone_number=phone_number,
        )
        .on_conflict_do_nothing(constraint="uq_whatsapp_accounts_phone_number_id")
        .returning(WhatsAppAccount.id)
    )
    return db.scalar(statement) is not None


def has_whatsapp_association(
    db: Session, *, user_id: UUID, waba_id: str, phone_number_id: str, phone_number: str
) -> bool:
    return (
        db.scalar(
            select(WhatsAppAccount.id).where(
                WhatsAppAccount.provider == "meta",
                WhatsAppAccount.user_id == user_id,
                WhatsAppAccount.waba_id == waba_id,
                WhatsAppAccount.phone_number_id == phone_number_id,
                WhatsAppAccount.phone_number == phone_number,
                WhatsAppAccount.is_active.is_(True),
            )
        )
        is not None
    )
