from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.contacts.models import Contact


def get_contact_by_whatsapp_id(db: Session, *, user_id: UUID, whatsapp_id: str) -> Contact | None:
    return db.scalar(
        select(Contact).where(Contact.user_id == user_id, Contact.whatsapp_id == whatsapp_id)
    )


def upsert_whatsapp_contact(
    db: Session, *, user_id: UUID, whatsapp_id: str, profile_name: str | None,
    phone_number: str | None = None,
) -> UUID:
    statement = insert(Contact).values(
        user_id=user_id,
        whatsapp_id=whatsapp_id,
        phone_number=whatsapp_id if phone_number is None else phone_number,
        profile_name=profile_name,
    )
    return db.execute(
        statement.on_conflict_do_update(
            constraint="uq_contacts_owner_whatsapp_id",
            set_={
                "phone_number": statement.excluded.phone_number,
                "profile_name": func.coalesce(
                    statement.excluded.profile_name, Contact.profile_name
                ),
            },
        ).returning(Contact.id)
    ).scalar_one()
