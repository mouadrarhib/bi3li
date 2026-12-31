from unicodedata import normalize
from uuid import UUID

from sqlalchemy.orm import Session

from app.labels import queries
from app.labels.schemas import (
    HUMAN_ASSISTANCE_ID,
    LabelCatalogEntry,
    LabelCreate,
    LabelDetails,
    LabelID,
    LabelUpdate,
)
from app.realtime.schemas import (
    ContactLabelsEvent,
    ContactLabelsEventData,
    LabelEvent,
    LabelEventData,
)
from app.realtime.service import event_transaction

HUMAN_ASSISTANCE = LabelDetails(
    id=HUMAN_ASSISTANCE_ID, name="Assistance humaine", color="amber", kind="system"
)


class SystemLabelImmutable(Exception):
    pass


class LabelNotFound(Exception):
    pass


class ContactNotFound(Exception):
    pass


def custom_id(label_id: LabelID) -> UUID:
    if not isinstance(label_id, UUID):
        raise SystemLabelImmutable
    return label_id


def name_key(name: str) -> str:
    return normalize("NFC", " ".join(name.split()).casefold())


class CustomerLabels:
    def __init__(self, db: Session, user_id: UUID) -> None:
        self.db = db
        self.user_id = user_id

    def list(self, *, account_id: UUID | None) -> list[LabelCatalogEntry]:
        labels = queries.list_labels(self.db, user_id=self.user_id, account_id=account_id)
        custom_labels = [
            LabelCatalogEntry(id=label.id, name=label.name, color=label.color, customer_count=count)
            for label, count, _ in labels
            if label is not None
        ]
        return [
            LabelCatalogEntry(**HUMAN_ASSISTANCE.model_dump(), customer_count=labels[0][2]),
            *custom_labels,
        ]

    def create(self, payload: LabelCreate) -> LabelDetails:
        with event_transaction(self.db) as events:
            label = queries.create_label(
                self.db,
                user_id=self.user_id,
                name=payload.name,
                normalized_name=name_key(payload.name),
                color=payload.color,
            )
            events.append(
                (
                    self.user_id,
                    LabelEvent(type="label.created", data=LabelEventData(label_id=label.id)),
                )
            )
            return LabelDetails.model_validate(label)

    def update(self, label_id: LabelID, payload: LabelUpdate) -> LabelDetails:
        label_id = custom_id(label_id)
        changes = {}
        if payload.name is not None:
            changes.update(name=payload.name, normalized_name=name_key(payload.name))
        if payload.color is not None:
            changes["color"] = payload.color
        with event_transaction(self.db) as events:
            label = queries.update_label(
                self.db, user_id=self.user_id, label_id=label_id, changes=changes
            )
            if label is None:
                raise LabelNotFound
            events.append(
                (
                    self.user_id,
                    LabelEvent(type="label.updated", data=LabelEventData(label_id=label_id)),
                )
            )
            return LabelDetails.model_validate(label)

    def delete(self, label_id: LabelID) -> None:
        label_id = custom_id(label_id)
        with event_transaction(self.db) as events:
            if not queries.delete_label(self.db, user_id=self.user_id, label_id=label_id):
                raise LabelNotFound
            events.append(
                (
                    self.user_id,
                    LabelEvent(type="label.deleted", data=LabelEventData(label_id=label_id)),
                )
            )

    def set_assignment(self, contact_id: UUID, label_id: LabelID, *, assigned: bool) -> None:
        label_id = custom_id(label_id)
        with event_transaction(self.db) as events:
            # Keep both parents present until the assignment commits.
            if not queries.lock_contact(self.db, user_id=self.user_id, contact_id=contact_id):
                raise ContactNotFound
            if not queries.lock_label(self.db, user_id=self.user_id, label_id=label_id):
                raise LabelNotFound
            change = queries.assign_label if assigned else queries.remove_label
            if change(self.db, user_id=self.user_id, contact_id=contact_id, label_id=label_id):
                events.append(
                    (
                        self.user_id,
                        ContactLabelsEvent(
                            data=ContactLabelsEventData(label_id=label_id, contact_id=contact_id)
                        ),
                    )
                )
