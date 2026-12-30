from collections.abc import Iterator
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    SQLColumnExpression,
    and_,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.conversations.models import Conversation, Message
from app.resource_library.models import (
    ConversationResourceVehicle,
    MessageResourceItem,
    Resource,
    ResourceItem,
    VehicleModel,
)
from app.resource_library.schemas import (
    AUTOMATIC_KINDS,
    MAX_AUTOMATIC_TEXT_CHARS,
    ApprovalChoice,
    CatalogVehicle,
    AutomaticUse,
    ItemFilters,
    ItemKind,
    PickerFilters,
    ResourceFilters,
    ResourceScope,
    Visibility,
)


def owned_vehicle(
    db: Session, user_id: UUID, vehicle_id: UUID, *, lock: bool = False
) -> VehicleModel | None:
    stmt = select(VehicleModel).where(
        VehicleModel.user_id == user_id, VehicleModel.id == vehicle_id
    )
    return db.scalar(stmt.with_for_update() if lock else stmt)


def catalog_vehicles(
    db: Session, user_id: UUID, *, ids: tuple[UUID, ...] | None = None
) -> dict[UUID, CatalogVehicle]:
    statement = select(VehicleModel).where(
        VehicleModel.user_id == user_id,
        VehicleModel.archived.is_(False),
    )
    if ids is None:
        statement = statement.order_by(VehicleModel.make, VehicleModel.model, VehicleModel.id)
    else:
        statement = (
            statement.where(VehicleModel.id.in_(ids))
            .order_by(VehicleModel.id)
            .with_for_update(read=True)
        )
    return {row.id: CatalogVehicle.model_validate(row) for row in db.scalars(statement)}


def list_vehicles(
    db: Session, user_id: UUID, *, q: str | None, limit: int, offset: int
) -> list[VehicleModel]:
    stmt = select(VehicleModel).where(VehicleModel.user_id == user_id)
    if q is not None:
        stmt = stmt.where(
            (VehicleModel.make + " " + VehicleModel.model).icontains(q, autoescape=True)
        )
    stmt = stmt.order_by(VehicleModel.make, VehicleModel.model, VehicleModel.id)
    return list(db.scalars(stmt.limit(limit).offset(offset)))


def owned_resource(
    db: Session, user_id: UUID, resource_id: UUID, *, lock: bool = False
) -> Resource | None:
    stmt = select(Resource).where(Resource.user_id == user_id, Resource.id == resource_id)
    return db.scalar(stmt.with_for_update() if lock else stmt)


def _owned_items(user_id: UUID, resource_id: UUID | SQLColumnExpression[UUID]) -> Select:
    return select(ResourceItem).where(
        ResourceItem.user_id == user_id, ResourceItem.resource_id == resource_id
    )


def _item_filters(filters: ItemFilters) -> list[ColumnElement[bool]]:
    conditions = []
    for column, value in (
        (ResourceItem.kind, filters.kind),
        (ResourceItem.language, filters.language),
        (ResourceItem.visibility, filters.visibility),
    ):
        if value is not None:
            conditions.append(column == value)
    return conditions


def _resource_filters(filters: ResourceFilters) -> list[ColumnElement[bool]]:
    conditions = []
    if filters.archived is not None:
        conditions.append(Resource.archived == filters.archived)
    if filters.favorites_only:
        conditions.append(Resource.favorite.is_(True))
    if filters.category is not None:
        conditions.append(func.lower(Resource.category) == func.lower(filters.category))
    if filters.vehicle_model_id is not None:
        conditions.append(Resource.vehicle_model_id == filters.vehicle_model_id)
    elif filters.scope == ResourceScope.GENERAL:
        conditions.append(Resource.vehicle_model_id.is_(None))
    elif filters.scope == ResourceScope.VEHICLE:
        conditions.append(Resource.vehicle_model_id.is_not(None))
    return conditions


def _resource_search(user_id: UUID, q: str) -> ColumnElement[bool]:
    matching_vehicle = select(VehicleModel.id).where(
        VehicleModel.user_id == user_id,
        VehicleModel.id == Resource.vehicle_model_id,
        (VehicleModel.make + " " + VehicleModel.model).icontains(q, autoescape=True),
    )
    return or_(
        Resource.title.icontains(q, autoescape=True),
        Resource.category.icontains(q, autoescape=True),
        matching_vehicle.exists(),
    )


def _item_search(q: str) -> ColumnElement[bool]:
    return or_(
        ResourceItem.title.icontains(q, autoescape=True),
        ResourceItem.text.icontains(q, autoescape=True),
    )


def list_resources(db: Session, user_id: UUID, filters: ResourceFilters) -> list[Resource]:
    stmt = select(Resource).where(Resource.user_id == user_id, *_resource_filters(filters))

    conditions = _item_filters(filters)
    items = _owned_items(user_id, Resource.id).where(*conditions)
    if conditions:
        stmt = stmt.where(items.exists())
    if (q := filters.q) is not None:
        stmt = stmt.where(or_(_resource_search(user_id, q), items.where(_item_search(q)).exists()))

    stmt = stmt.order_by(Resource.created_at.desc(), Resource.id.desc())
    return list(db.scalars(stmt.limit(filters.limit).offset(filters.offset)))


def _picker_matches(user_id: UUID, filters: PickerFilters) -> Select:
    filters = filters.model_copy(
        update={"visibility": Visibility.CUSTOMER_FACING, "archived": False}
    )
    active_vehicle = (
        select(VehicleModel.id)
        .where(
            VehicleModel.user_id == user_id,
            VehicleModel.id == Resource.vehicle_model_id,
            VehicleModel.archived.is_(False),
        )
        .exists()
    )
    stmt = (
        select(Resource, ResourceItem)
        .join(
            ResourceItem,
            and_(ResourceItem.user_id == Resource.user_id, ResourceItem.resource_id == Resource.id),
        )
        .where(
            Resource.user_id == user_id,
            *_resource_filters(filters),
            *_item_filters(filters),
            or_(Resource.vehicle_model_id.is_(None), active_vehicle),
        )
    )
    if (q := filters.q) is not None:
        stmt = stmt.where(or_(_resource_search(user_id, q), _item_search(q)))
    if filters.resource_id is not None:
        stmt = stmt.where(Resource.id == filters.resource_id)
    return stmt


def list_picker_items(
    db: Session, user_id: UUID, filters: PickerFilters
) -> list[tuple[Resource, ResourceItem]]:
    stmt = _picker_matches(user_id, filters)
    if filters.recent_only:
        usage = _sent_usage(user_id).subquery()
        stmt = stmt.join(usage, usage.c.item_id == ResourceItem.id).order_by(
            usage.c.last_sent.desc()
        )
    stmt = stmt.order_by(
        Resource.created_at.desc(),
        Resource.id.desc(),
        ResourceItem.position,
        ResourceItem.created_at,
        ResourceItem.id,
    )
    return list(db.execute(stmt.limit(filters.limit).offset(filters.offset)).tuples())


def list_picker_groups(
    db: Session, user_id: UUID, filters: PickerFilters
) -> list[tuple[Resource, int, int]]:
    stmt = (
        _picker_matches(user_id, filters)
        .with_only_columns(
            Resource,
            func.count(ResourceItem.id),
            func.count(ResourceItem.id).filter(ResourceItem.kind == ItemKind.PHOTO),
        )
        .group_by(Resource.id)
    )
    if filters.recent_only:
        usage = _sent_usage(user_id).subquery()
        stmt = stmt.join(usage, usage.c.item_id == ResourceItem.id).order_by(
            func.max(usage.c.last_sent).desc()
        )
    stmt = stmt.order_by(Resource.created_at.desc(), Resource.id.desc())
    return list(db.execute(stmt.limit(filters.limit).offset(filters.offset)).tuples())


def selectable_resource_ids(db: Session, user_id: UUID, ids: set[UUID]) -> set[UUID]:
    stmt = (
        _picker_matches(user_id, PickerFilters())
        .with_only_columns(Resource.id)
        .where(Resource.id.in_(ids))
        .distinct()
    )
    return set(db.scalars(stmt))


def approved_text_items(
    db: Session,
    user_id: UUID,
    resource_ids: set[UUID],
    *,
    limit: int,
    max_chars: int,
) -> list[ResourceItem]:
    stmt = (
        _picker_matches(user_id, PickerFilters(kind=ItemKind.TEXT))
        .with_only_columns(ResourceItem)
        .where(
            Resource.id.in_(resource_ids),
            ResourceItem.language.is_not(None),
            func.btrim(ResourceItem.text) != "",
            func.length(ResourceItem.text) <= max_chars,
        )
        .order_by(Resource.created_at.desc(), Resource.id, ResourceItem.position, ResourceItem.id)
        .limit(limit)
    )
    return list(db.scalars(stmt))


def automatically_approved_items(
    db: Session, user_id: UUID, resource_ids: set[UUID], *, limit: int,
) -> list[ResourceItem]:
    return list(
        db.scalars(
            select(ResourceItem)
            .where(
                ResourceItem.user_id == user_id,
                ResourceItem.resource_id.in_(resource_ids),
                ResourceItem.automatic_use.is_not(None),
                ResourceItem.kind != ItemKind.PHOTO,
                ResourceItem.visibility == Visibility.CUSTOMER_FACING,
            )
            .order_by(ResourceItem.position, ResourceItem.id)
            .limit(limit)
        )
    )


def non_photo_resource_ids(db: Session, user_id: UUID, resource_ids: set[UUID]) -> set[UUID]:
    return set(db.scalars(
        _picker_matches(user_id, PickerFilters())
        .with_only_columns(Resource.id)
        .where(Resource.id.in_(resource_ids), ResourceItem.kind != ItemKind.PHOTO)
        .distinct()
    ))


def _automatic_vehicle_photos(user_id: UUID) -> Select:
    return _picker_matches(user_id, PickerFilters(kind=ItemKind.PHOTO)).where(
        Resource.vehicle_model_id.is_not(None),
        ResourceItem.automatic_use == AutomaticUse.VEHICLE_PHOTO,
    )


def vehicles_with_automatic_photos(db: Session, user_id: UUID) -> set[UUID]:
    return set(db.scalars(
        _automatic_vehicle_photos(user_id)
        .with_only_columns(Resource.vehicle_model_id)
        .distinct()
    ))


def automatic_vehicle_photos(
    db: Session, user_id: UUID, vehicle_id: UUID,
) -> list[ResourceItem]:
    return list(db.scalars(
        _automatic_vehicle_photos(user_id)
        .with_only_columns(ResourceItem)
        .where(Resource.vehicle_model_id == vehicle_id)
        .order_by(Resource.created_at.desc(), Resource.id.desc(), ResourceItem.position, ResourceItem.id)
    ))


def revoke_automatic_items(db: Session, user_id: UUID, resource_id: UUID) -> None:
    db.execute(
        update(ResourceItem)
        .where(
            ResourceItem.user_id == user_id,
            ResourceItem.resource_id == resource_id,
            ResourceItem.automatic_use.is_not(None),
        )
        .values(automatic_use=None)
    )


def _approvable_text() -> ColumnElement[bool]:
    return and_(
        ResourceItem.language.is_not(None),
        func.length(ResourceItem.text).between(1, MAX_AUTOMATIC_TEXT_CHARS),
    )


def approval_groups(db: Session, user_id: UUID) -> list[tuple[UUID, str, ItemKind, int]]:
    supported_kinds = {kind for kinds in AUTOMATIC_KINDS.values() for kind in kinds}
    stmt = (
        _picker_matches(user_id, PickerFilters())
        .where(
            ResourceItem.automatic_use.is_(None),
            ResourceItem.kind.in_(supported_kinds),
            or_(ResourceItem.kind != ItemKind.PHOTO, Resource.vehicle_model_id.is_not(None)),
            or_(ResourceItem.kind != ItemKind.TEXT, _approvable_text()),
        )
        .with_only_columns(Resource.id, Resource.title, ResourceItem.kind, func.count())
        .group_by(Resource.id, Resource.title, ResourceItem.kind)
        .order_by(Resource.title, Resource.id, ResourceItem.kind)
    )
    return [
        (resource_id, title, ItemKind(kind), count)
        for resource_id, title, kind, count in db.execute(stmt)
    ]


def approve_items(db: Session, user_id: UUID, choice: ApprovalChoice) -> int:
    stmt = (
        update(ResourceItem)
        .where(
            ResourceItem.user_id == user_id,
            ResourceItem.resource_id == choice.resource_id,
            ResourceItem.kind == choice.kind,
            ResourceItem.visibility == Visibility.CUSTOMER_FACING,
            ResourceItem.automatic_use.is_(None),
        )
        .values(automatic_use=choice.use)
        .returning(ResourceItem.id)
    )
    if choice.kind == ItemKind.TEXT:
        stmt = stmt.where(_approvable_text())
    return len(db.scalars(stmt).all())


def recommendation_items(
    db: Session, user_id: UUID, *, limit: int, ids: list[UUID] | None
) -> Iterator[tuple[Resource, UUID, str, str | None, int | None, str | None, str | None]]:
    matches = _picker_matches(user_id, PickerFilters())
    if ids is not None:
        matches = matches.where(Resource.id.in_(ids))
    candidates = (
        matches.with_only_columns(Resource.id)
        .group_by(Resource.id)
        .order_by(Resource.created_at.desc(), Resource.id.desc())
        .limit(limit)
    )
    vehicle = aliased(VehicleModel)
    stmt = (
        matches.where(Resource.id.in_(candidates))
        .outerjoin(
            vehicle,
            and_(
                vehicle.user_id == Resource.user_id,
                vehicle.id == Resource.vehicle_model_id,
            ),
        )
        .with_only_columns(
            Resource,
            ResourceItem.id,
            ResourceItem.kind,
            ResourceItem.mime_type,
            ResourceItem.size_bytes,
            vehicle.make,
            vehicle.model,
        )
        .order_by(
            Resource.created_at.desc(), Resource.id.desc(), ResourceItem.kind != ItemKind.TEXT
        )
    )
    yield from db.execute(stmt.execution_options(yield_per=100)).tuples()


def _sent_usage(user_id: UUID) -> Select:
    return (
        select(
            MessageResourceItem.resource_item_id.label("item_id"),
            func.max(Message.message_timestamp).label("last_sent"),
        )
        .join(
            Message,
            and_(
                Message.user_id == MessageResourceItem.user_id,
                Message.conversation_id == MessageResourceItem.conversation_id,
                Message.id == MessageResourceItem.message_id,
            ),
        )
        .where(
            MessageResourceItem.user_id == user_id,
            Message.direction == "outbound",
            Message.status.in_(("sent", "delivered", "read")),
        )
        .group_by(MessageResourceItem.resource_item_id)
    )


def last_sent_to_customer(
    db: Session, user_id: UUID, contact_id: UUID, item_ids: list[UUID]
) -> dict[UUID, datetime]:
    conversations = select(Conversation.id).where(
        Conversation.user_id == user_id, Conversation.contact_id == contact_id
    )
    stmt = _sent_usage(user_id).where(
        MessageResourceItem.resource_item_id.in_(item_ids),
        MessageResourceItem.conversation_id.in_(conversations),
    )
    return {item_id: timestamp for item_id, timestamp in db.execute(stmt).tuples()}


def owned_contact_id(db: Session, user_id: UUID, conversation_id: UUID) -> UUID | None:
    return db.scalar(
        select(Conversation.contact_id).where(
            Conversation.user_id == user_id,
            Conversation.id == conversation_id,
        )
    )


def picker_vehicle(db: Session, user_id: UUID, conversation_id: UUID) -> UUID | None:
    return db.scalar(
        select(ConversationResourceVehicle.vehicle_model_id)
        .join(
            VehicleModel,
            and_(
                VehicleModel.user_id == ConversationResourceVehicle.user_id,
                VehicleModel.id == ConversationResourceVehicle.vehicle_model_id,
            ),
        )
        .where(
            ConversationResourceVehicle.user_id == user_id,
            ConversationResourceVehicle.conversation_id == conversation_id,
            VehicleModel.archived.is_(False),
        )
    )


def save_picker_vehicle(
    db: Session, user_id: UUID, conversation_id: UUID, vehicle_model_id: UUID | None
) -> None:
    if vehicle_model_id is None:
        db.execute(
            delete(ConversationResourceVehicle).where(
                ConversationResourceVehicle.user_id == user_id,
                ConversationResourceVehicle.conversation_id == conversation_id,
            )
        )
        return
    stmt = insert(ConversationResourceVehicle).values(
        user_id=user_id,
        conversation_id=conversation_id,
        vehicle_model_id=vehicle_model_id,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                ConversationResourceVehicle.user_id,
                ConversationResourceVehicle.conversation_id,
            ],
            set_={"vehicle_model_id": stmt.excluded.vehicle_model_id},
        )
    )


def active_vehicles(db: Session, user_id: UUID, ids: set[UUID]) -> set[UUID]:
    return set(
        db.scalars(
            select(VehicleModel.id)
            .where(
                VehicleModel.user_id == user_id,
                VehicleModel.id.in_(ids),
                VehicleModel.archived.is_(False),
            )
            .order_by(VehicleModel.id)
            .with_for_update(read=True)
        )
    )


def lock_shareable_items(
    db: Session, user_id: UUID, item_ids: tuple[UUID, ...], *, text: bool
) -> list[ResourceItem]:
    # Pin parent resources before their items, matching the library's write order.
    parent_ids = select(ResourceItem.resource_id).where(
        ResourceItem.user_id == user_id,
        ResourceItem.id.in_(item_ids),
    )
    resources = list(
        db.scalars(
            select(Resource)
            .where(
                Resource.user_id == user_id,
                Resource.id.in_(parent_ids),
                Resource.archived.is_(False),
            )
            .order_by(Resource.id)
            .with_for_update(read=True)
        )
    )
    vehicle_ids = {
        resource.vehicle_model_id for resource in resources if resource.vehicle_model_id is not None
    }
    active = active_vehicles(db, user_id, vehicle_ids) if vehicle_ids else set()
    allowed = [
        resource.id
        for resource in resources
        if resource.vehicle_model_id is None or resource.vehicle_model_id in active
    ]
    if not allowed:
        return []
    kind = ResourceItem.kind == ItemKind.TEXT if text else ResourceItem.kind != ItemKind.TEXT
    return list(
        db.scalars(
            select(ResourceItem)
            .where(
                ResourceItem.user_id == user_id,
                ResourceItem.id.in_(item_ids),
                ResourceItem.resource_id.in_(allowed),
                ResourceItem.visibility == Visibility.CUSTOMER_FACING,
                kind,
            )
            .order_by(ResourceItem.id)
            .with_for_update(read=True)
        )
    )


def owned_item(db: Session, user_id: UUID, resource_id: UUID, item_id: UUID) -> ResourceItem | None:
    return db.scalar(_owned_items(user_id, resource_id).where(ResourceItem.id == item_id))


def list_items(
    db: Session, user_id: UUID, resource_id: UUID, filters: ItemFilters
) -> list[ResourceItem]:
    stmt = _owned_items(user_id, resource_id).where(*_item_filters(filters))
    stmt = stmt.order_by(ResourceItem.position, ResourceItem.created_at, ResourceItem.id)
    return list(db.scalars(stmt.limit(filters.limit).offset(filters.offset)))


def media_item_ids(db: Session, user_id: UUID, resource_id: UUID) -> list[UUID]:
    stmt = select(ResourceItem.id).where(
        ResourceItem.user_id == user_id,
        ResourceItem.resource_id == resource_id,
        ResourceItem.kind != ItemKind.TEXT,
    )
    return list(db.scalars(stmt))
