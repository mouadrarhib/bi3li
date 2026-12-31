from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Exists, Select, Subquery, and_, delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by, insert
from sqlalchemy.orm import Session

from app.assistance.queries import assistance_counts
from app.contacts.models import Contact
from app.conversations.models import Conversation
from app.labels.models import ContactLabel, CustomerLabel


def list_labels(
    db: Session, *, user_id: UUID, account_id: UUID | None
) -> Sequence[tuple[CustomerLabel | None, int, int]]:
    inbox = select(Conversation.id).where(
        Conversation.user_id == ContactLabel.user_id,
        Conversation.contact_id == ContactLabel.contact_id,
    )
    if account_id is not None:
        inbox = inbox.where(Conversation.whatsapp_account_id == account_id)
    # An assignment is already unique per customer and label. EXISTS avoids counting threads.
    counts = (
        select(ContactLabel.label_id, func.count().label("customer_count"))
        .where(ContactLabel.user_id == user_id, inbox.exists())
        .group_by(ContactLabel.label_id)
        .subquery()
    )
    system = select(
        assistance_counts(user_id, account_id).scalar_subquery().label("total")
    ).subquery()
    statement = (
        select(CustomerLabel, func.coalesce(counts.c.customer_count, 0), system.c.total)
        .select_from(system)
        .outerjoin(CustomerLabel, CustomerLabel.user_id == user_id)
        .outerjoin(counts, counts.c.label_id == CustomerLabel.id)
        .order_by(CustomerLabel.normalized_name)
    )
    return db.execute(statement).tuples().all()


def has_contact_label(label_id: UUID) -> Exists:
    return (
        select(ContactLabel.label_id)
        .where(
            ContactLabel.user_id == Conversation.user_id,
            ContactLabel.contact_id == Conversation.contact_id,
            ContactLabel.label_id == label_id,
        )
        .exists()
    )


def summarize_contact_labels(contacts: Select[tuple[UUID, UUID]]) -> Subquery:
    """Group only the contacts selected for the current conversation page."""
    label = func.jsonb_build_object(
        "id", CustomerLabel.id, "name", CustomerLabel.name, "color", CustomerLabel.color
    )
    return (
        select(
            ContactLabel.user_id,
            ContactLabel.contact_id,
            func.jsonb_agg(
                aggregate_order_by(label, CustomerLabel.normalized_name), type_=JSONB
            ).label("labels"),
        )
        .join(
            CustomerLabel,
            and_(
                CustomerLabel.user_id == ContactLabel.user_id,
                CustomerLabel.id == ContactLabel.label_id,
            ),
        )
        .where(tuple_(ContactLabel.user_id, ContactLabel.contact_id).in_(contacts))
        .group_by(ContactLabel.user_id, ContactLabel.contact_id)
        .subquery("contact_label_summaries")
    )


def create_label(
    db: Session, *, user_id: UUID, name: str, normalized_name: str, color: str
) -> CustomerLabel:
    label = CustomerLabel(user_id=user_id, name=name, normalized_name=normalized_name, color=color)
    db.add(label)
    db.flush()
    return label


def update_label(
    db: Session, *, user_id: UUID, label_id: UUID, changes: dict[str, str]
) -> CustomerLabel | None:
    return db.scalar(
        update(CustomerLabel)
        .where(CustomerLabel.user_id == user_id, CustomerLabel.id == label_id)
        .values(**changes)
        .returning(CustomerLabel)
    )


def delete_label(db: Session, *, user_id: UUID, label_id: UUID) -> bool:
    deleted = db.scalar(
        delete(CustomerLabel)
        .where(CustomerLabel.user_id == user_id, CustomerLabel.id == label_id)
        .returning(CustomerLabel.id)
    )
    return deleted is not None


def lock_contact(db: Session, *, user_id: UUID, contact_id: UUID) -> bool:
    locked = db.scalar(
        select(Contact.id)
        .where(Contact.user_id == user_id, Contact.id == contact_id)
        .with_for_update(read=True, key_share=True)
    )
    return locked is not None


def lock_label(db: Session, *, user_id: UUID, label_id: UUID) -> bool:
    locked = db.scalar(
        select(CustomerLabel.id)
        .where(CustomerLabel.user_id == user_id, CustomerLabel.id == label_id)
        .with_for_update(read=True, key_share=True)
    )
    return locked is not None


def assign_label(db: Session, *, user_id: UUID, contact_id: UUID, label_id: UUID) -> bool:
    inserted = db.scalar(
        insert(ContactLabel)
        .values(user_id=user_id, contact_id=contact_id, label_id=label_id)
        .on_conflict_do_nothing(index_elements=["user_id", "contact_id", "label_id"])
        .returning(ContactLabel.label_id)
    )
    return inserted is not None


def remove_label(db: Session, *, user_id: UUID, contact_id: UUID, label_id: UUID) -> bool:
    removed = db.scalar(
        delete(ContactLabel)
        .where(
            ContactLabel.user_id == user_id,
            ContactLabel.contact_id == contact_id,
            ContactLabel.label_id == label_id,
        )
        .returning(ContactLabel.label_id)
    )
    return removed is not None
