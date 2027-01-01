from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth.models import User
from app.contacts.models import Contact
from app.whatsapp.models import GoWAAlias, GoWADelivery, GoWAPendingReceipt, WhatsAppAccount


def gowa_account(
    db: Session, *, slot: str, user_id: UUID | None = None, lock: bool = False
) -> WhatsAppAccount | None:
    statement = (
        select(WhatsAppAccount)
        .join(User, User.id == WhatsAppAccount.user_id)
        .where(
            WhatsAppAccount.provider == "gowa",
            WhatsAppAccount.phone_number_id == f"gowa:{slot}",
            WhatsAppAccount.is_active.is_(True),
            User.is_active.is_(True),
        )
    )
    if user_id is not None:
        statement = statement.where(WhatsAppAccount.user_id == user_id)
    if lock:
        statement = statement.with_for_update(of=WhatsAppAccount)
    return db.scalar(statement)


def gowa_connections(user_id: UUID) -> Select[tuple[WhatsAppAccount]]:
    return select(WhatsAppAccount).where(
        WhatsAppAccount.user_id == user_id, WhatsAppAccount.provider == "gowa"
    )


def contacts_for_aliases(db: Session, account: WhatsAppAccount, aliases: set[str]) -> list[Contact]:
    return list(
        db.scalars(
            select(Contact)
            .join(GoWAAlias, GoWAAlias.contact_id == Contact.id)
            .where(
                GoWAAlias.account_id == account.id,
                GoWAAlias.identity.in_(aliases),
                Contact.user_id == account.user_id,
            )
            .distinct()
        )
    )


def known_aliases(db: Session, *, account_id: UUID, contact_id: UUID) -> set[str]:
    return set(
        db.scalars(
            select(GoWAAlias.identity).where(
                GoWAAlias.account_id == account_id,
                GoWAAlias.contact_id == contact_id,
            )
        )
    )


def save_aliases(
    db: Session,
    *,
    account: WhatsAppAccount,
    contact_id: UUID,
    aliases: set[str],
) -> None:
    db.execute(
        insert(GoWAAlias)
        .values(
            [
                {
                    "account_id": account.id,
                    "user_id": account.user_id,
                    "contact_id": contact_id,
                    "identity": alias,
                }
                for alias in sorted(aliases)
            ]
        )
        .on_conflict_do_nothing()
    )


def reserve_delivery(db: Session, *, account_id: UUID, delivery_id: UUID, digest: str) -> bool:
    statement = (
        insert(GoWADelivery)
        .values(
            account_id=account_id,
            id=delivery_id,
            body_digest=digest,
        )
        .on_conflict_do_nothing()
        .returning(GoWADelivery.id)
    )
    return db.scalar(statement) is not None


def stage_receipt(
    db: Session, account_id: UUID, provider_id: str, status: str, timestamp: datetime
) -> None:
    db.execute(
        insert(GoWAPendingReceipt)
        .values(
            account_id=account_id,
            provider_id=provider_id,
            status=status,
            timestamp=timestamp,
        )
        .on_conflict_do_nothing()
    )


def take_receipts(
    db: Session,
    account_id: UUID,
    provider_ids: set[str],
) -> list[tuple[str, datetime]]:
    return list(
        db.execute(
            delete(GoWAPendingReceipt)
            .where(
                GoWAPendingReceipt.account_id == account_id,
                GoWAPendingReceipt.provider_id.in_(provider_ids),
            )
            .returning(GoWAPendingReceipt.status, GoWAPendingReceipt.timestamp)
        ).tuples()
    )


def prune_event_tracking(
    db: Session, account_id: UUID, *, old_delivery: datetime, old_receipt: datetime
) -> None:
    for model, cutoff in ((GoWADelivery, old_delivery), (GoWAPendingReceipt, old_receipt)):
        db.execute(delete(model).where(model.account_id == account_id, model.created_at < cutoff))
