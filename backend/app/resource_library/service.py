from hashlib import file_digest
from io import BytesIO
from logging import getLogger
from stat import S_ISREG
from typing import BinaryIO
from uuid import UUID, uuid4

from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app.resource_library import queries
from app.resource_library.models import Resource, ResourceItem, VehicleModel
from app.resource_library.schemas import (
    AUTOMATIC_KINDS,
    MAX_AUTOMATIC_TEXT_CHARS,
    ApprovalChoice,
    ApprovalGroup,
    AutomaticUse,
    CatalogResource,
    ItemFilters,
    ItemKind,
    ItemMetadata,
    ItemUpdate,
    ItemView,
    PickerFilters,
    PickerGroupView,
    PickerItemView,
    ResourceCreate,
    ResourceFilters,
    ResourceUpdate,
    ResourceView,
    TextItemCreate,
    VehicleCreate,
    VehicleFilters,
    VehicleUpdate,
    VehicleView,
    Visibility,
)
from app.whatsapp.media import (
    InvalidMedia,
    MediaFile,
    MediaStorage,
    get_format,
    mime_base,
    safe_filename,
)
from app.whatsapp.voice import VOICE_INPUTS

logger = getLogger(__name__)


class LibraryNotFound(Exception):
    pass


class InvalidItemUpdate(Exception):
    pass


def _remove_media(storage: MediaStorage, item_id: UUID) -> None:
    try:
        storage.path(item_id).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove a deleted resource library media file")


def _require_media_file(storage: MediaStorage, item_id: UUID, size: int | None) -> int:
    try:
        storage.require_private_root()
        info = storage.path(item_id).lstat()
    except FileNotFoundError:
        raise LibraryNotFound("Resource media unavailable") from None
    if not S_ISREG(info.st_mode) or not 0 < info.st_size == size:
        raise LibraryNotFound("Resource media unavailable")
    return info.st_size


def lock_shareable_file(
    db: Session, user_id: UUID, item_id: UUID, storage: MediaStorage
) -> MediaFile:
    """Pin a customer-facing media item until its outgoing attachment is reserved."""
    items = queries.lock_shareable_items(db, user_id, (item_id,), text=False)
    if not items or items[0].mime_type is None or not storage.allows(items[0].mime_type):
        raise LibraryNotFound("Customer-facing media item not found")
    item = items[0]
    size = _require_media_file(storage, item.id, item.size_bytes)
    path = storage.path(item.id)
    with path.open("rb") as file:
        digest = file_digest(file, "sha256").hexdigest()
    return MediaFile(
        path,
        item.mime_type,
        size,
        digest,
        safe_filename(item.filename, item.mime_type),
        voice=item.mime_type == "audio/ogg",
    )


def verify_shareable_text(db: Session, user_id: UUID, item_ids: tuple[UUID, ...]) -> None:
    if len(queries.lock_shareable_items(db, user_id, item_ids, text=True)) != len(item_ids):
        raise LibraryNotFound("One or more customer-facing text sources are no longer available")


class ResourceLibrary:
    def __init__(self, db: Session, user_id: UUID) -> None:
        self.db = db
        self.user_id = user_id

    def _vehicle(self, vehicle_id: UUID, *, lock: bool = False) -> VehicleModel:
        vehicle = queries.owned_vehicle(self.db, self.user_id, vehicle_id, lock=lock)
        if vehicle is None:
            raise LibraryNotFound("Vehicle model not found")
        return vehicle

    def get_vehicle(self, vehicle_id: UUID) -> VehicleView:
        return VehicleView.model_validate(self._vehicle(vehicle_id))

    def list_vehicles(self, filters: VehicleFilters) -> list[VehicleView]:
        vehicles = queries.list_vehicles(
            self.db, self.user_id, q=filters.q, limit=filters.limit, offset=filters.offset
        )
        return [VehicleView.model_validate(vehicle) for vehicle in vehicles]

    def create_vehicle(self, payload: VehicleCreate) -> VehicleView:
        with self.db.begin():
            vehicle = VehicleModel(user_id=self.user_id, archived=False, **payload.model_dump())
            self.db.add(vehicle)
            self.db.flush()
            return VehicleView.model_validate(vehicle)

    def update_vehicle(self, vehicle_id: UUID, payload: VehicleUpdate) -> VehicleView:
        with self.db.begin():
            vehicle = self._vehicle(vehicle_id, lock=True)
            for field, value in payload.model_dump(exclude_unset=True).items():
                setattr(vehicle, field, value)
            self.db.flush()
            return VehicleView.model_validate(vehicle)

    def delete_vehicle(self, vehicle_id: UUID, storage: MediaStorage) -> None:
        with self.db.begin():
            vehicle = self._vehicle(vehicle_id, lock=True)
            cover_id = vehicle.cover_id
            self.db.delete(vehicle)
        if cover_id is not None:
            _remove_media(storage, cover_id)

    def get_cover(self, vehicle_id: UUID) -> tuple[UUID, str]:
        vehicle = self._vehicle(vehicle_id)
        if vehicle.cover_id is None or vehicle.cover_mime_type is None:
            raise LibraryNotFound("Vehicle cover not found")
        return vehicle.cover_id, vehicle.cover_mime_type

    def upload_cover(
        self, vehicle_id: UUID, storage: MediaStorage, source: BinaryIO, *, mime: str | None
    ) -> VehicleView:
        with self.db.begin():
            self._vehicle(vehicle_id)
        mime = mime_base(mime)
        if get_format(mime).type != "image":
            raise InvalidMedia("Choose a JPEG or PNG cover image.")
        with storage.temporary() as path:
            media = storage.stage_upload(source, path, mime=mime, name=None, voice=False)
            with self.db.begin():
                vehicle = self._vehicle(vehicle_id, lock=True)
                previous_cover = vehicle.cover_id
                vehicle.cover_id = uuid4()
                vehicle.cover_mime_type = media.mime
                self.db.flush()
                result = VehicleView.model_validate(vehicle)
                # Keep the file if the commit outcome is unknown, as with item uploads.
                storage.path(vehicle.cover_id).hardlink_to(media.path)
        if previous_cover is not None:
            _remove_media(storage, previous_cover)
        return result

    def delete_cover(self, vehicle_id: UUID, storage: MediaStorage) -> VehicleView:
        with self.db.begin():
            vehicle = self._vehicle(vehicle_id, lock=True)
            cover_id = vehicle.cover_id
            vehicle.cover_id = vehicle.cover_mime_type = None
            self.db.flush()
            result = VehicleView.model_validate(vehicle)
        if cover_id is not None:
            _remove_media(storage, cover_id)
        return result

    def _resource(self, resource_id: UUID, *, lock: bool = False) -> Resource:
        resource = queries.owned_resource(self.db, self.user_id, resource_id, lock=lock)
        if resource is None:
            raise LibraryNotFound("Resource not found")
        return resource

    def get_resource(self, resource_id: UUID) -> ResourceView:
        return ResourceView.model_validate(self._resource(resource_id))

    def list_resources(self, filters: ResourceFilters) -> list[ResourceView]:
        resources = queries.list_resources(self.db, self.user_id, filters)
        return [ResourceView.model_validate(resource) for resource in resources]

    def recommendation_catalog(
        self,
        storage: MediaStorage,
        *,
        limit: int,
        ids: list[UUID] | None = None,
    ) -> list[CatalogResource]:
        entries: dict[UUID, CatalogResource] = {}
        formats: dict[UUID, set[ItemKind]] = {}
        for resource, item_id, kind, mime, size, make, model in queries.recommendation_items(
            self.db, self.user_id, limit=limit, ids=ids
        ):
            item_kind = ItemKind(kind)
            if item_kind in formats.get(resource.id, ()):
                continue
            if kind != ItemKind.TEXT:
                if mime is None:
                    continue
                try:
                    _require_media_file(storage, item_id, size)
                except (LibraryNotFound, OSError):
                    continue
            formats.setdefault(resource.id, set()).add(item_kind)
            entries[resource.id] = CatalogResource(
                id=resource.id,
                title=resource.title,
                description=resource.description or resource.category,
                vehicle_id=resource.vehicle_model_id,
                vehicle=f"{make} {model}" if make is not None and model is not None else None,
                vehicle_model=model,
            )
        return [
            entry.model_copy(update={"formats": tuple(sorted(formats[entry.id]))})
            for entry in entries.values()
        ]

    def _contact_id(self, conversation_id: UUID) -> UUID:
        contact_id = queries.owned_contact_id(self.db, self.user_id, conversation_id)
        if contact_id is None:
            raise LibraryNotFound("Conversation not found")
        return contact_id

    def get_picker_vehicle(self, conversation_id: UUID) -> UUID | None:
        self._contact_id(conversation_id)
        return queries.picker_vehicle(self.db, self.user_id, conversation_id)

    def save_picker_vehicle(self, conversation_id: UUID, vehicle_id: UUID | None) -> None:
        with self.db.begin():
            self._contact_id(conversation_id)
            if vehicle_id is not None and not queries.active_vehicles(
                self.db, self.user_id, {vehicle_id}
            ):
                raise LibraryNotFound("Active vehicle model not found")
            queries.save_picker_vehicle(self.db, self.user_id, conversation_id, vehicle_id)

    def list_picker_items(self, filters: PickerFilters) -> list[PickerItemView]:
        contact_id = self._contact_id(filters.conversation_id) if filters.conversation_id else None
        rows = queries.list_picker_items(self.db, self.user_id, filters)
        history = (
            queries.last_sent_to_customer(
                self.db, self.user_id, contact_id, [item.id for _, item in rows]
            )
            if contact_id is not None and rows
            else {}
        )
        return [
            PickerItemView(
                resource=ResourceView.model_validate(resource),
                item=ItemView.model_validate(item),
                last_sent_at=history.get(item.id),
            )
            for resource, item in rows
        ]

    def list_picker_groups(self, filters: PickerFilters) -> list[PickerGroupView]:
        if filters.conversation_id is not None:
            self._contact_id(filters.conversation_id)
        return [
            PickerGroupView(
                resource=ResourceView.model_validate(resource),
                item_count=item_count,
                photo_count=photo_count,
            )
            for resource, item_count, photo_count in queries.list_picker_groups(
                self.db, self.user_id, filters
            )
        ]

    def create_resource(self, payload: ResourceCreate) -> ResourceView:
        with self.db.begin():
            if payload.vehicle_model_id is not None:
                self._vehicle(payload.vehicle_model_id)
            resource = Resource(
                user_id=self.user_id, archived=False, favorite=False, **payload.model_dump()
            )
            self.db.add(resource)
            self.db.flush()
            return ResourceView.model_validate(resource)

    def update_resource(self, resource_id: UUID, payload: ResourceUpdate) -> ResourceView:
        with self.db.begin():
            resource = self._resource(resource_id, lock=True)
            if payload.vehicle_model_id is not None:
                self._vehicle(payload.vehicle_model_id)
            changes = payload.model_dump(exclude_unset=True)
            if (
                changes.get("vehicle_model_id", resource.vehicle_model_id)
                != resource.vehicle_model_id
            ):
                queries.revoke_automatic_items(self.db, self.user_id, resource_id)
            for field, value in changes.items():
                setattr(resource, field, value)
            self.db.flush()
            return ResourceView.model_validate(resource)

    def delete_resource(self, resource_id: UUID, storage: MediaStorage) -> None:
        with self.db.begin():
            resource = self._resource(resource_id, lock=True)
            media_ids = queries.media_item_ids(self.db, self.user_id, resource_id)
            self.db.delete(resource)
        for item_id in media_ids:
            _remove_media(storage, item_id)

    def list_items(self, resource_id: UUID, filters: ItemFilters) -> list[ItemView]:
        self._resource(resource_id)
        items = queries.list_items(self.db, self.user_id, resource_id, filters)
        return [ItemView.model_validate(item) for item in items]

    def approve_vehicle_photos(self, resource_id: UUID) -> int:
        return self.approve_items([
            ApprovalChoice(
                resource_id=resource_id, kind=ItemKind.PHOTO, use=AutomaticUse.VEHICLE_PHOTO
            )
        ])

    def approval_groups(self) -> list[ApprovalGroup]:
        return [
            ApprovalGroup(
                resource_id=resource_id,
                title=title,
                kind=kind,
                item_count=count,
                uses=[use for use, kinds in AUTOMATIC_KINDS.items() if kind in kinds],
            )
            for resource_id, title, kind, count in queries.approval_groups(self.db, self.user_id)
        ]

    def approve_items(self, choices: list[ApprovalChoice]) -> int:
        with self.db.begin():
            # Lock all parent resources before vehicles/items, in dispatch order.
            resources = {
                resource_id: self._resource(resource_id, lock=True)
                for resource_id in sorted({choice.resource_id for choice in choices})
            }
            vehicles = {r.vehicle_model_id for r in resources.values() if r.vehicle_model_id}
            if any(r.archived for r in resources.values()) or (
                vehicles and queries.active_vehicles(self.db, self.user_id, vehicles) != vehicles
            ):
                raise InvalidItemUpdate("Only active resources and vehicles can be approved.")
            if any(
                choice.kind == ItemKind.PHOTO
                and resources[choice.resource_id].vehicle_model_id is None
                for choice in choices
            ):
                raise InvalidItemUpdate("Photos need an active vehicle to be approved.")
            return sum(queries.approve_items(self.db, self.user_id, choice) for choice in choices)

    def _item(self, resource_id: UUID, item_id: UUID) -> ResourceItem:
        item = queries.owned_item(self.db, self.user_id, resource_id, item_id)
        if item is None:
            raise LibraryNotFound("Resource item not found")
        return item

    def get_item(self, resource_id: UUID, item_id: UUID) -> ItemView:
        return ItemView.model_validate(self._item(resource_id, item_id))

    def photo_thumbnail(self, resource_id: UUID, item_id: UUID, storage: MediaStorage) -> bytes:
        item = self._item(resource_id, item_id)
        if item.kind != ItemKind.PHOTO:
            raise LibraryNotFound("Photo not found")
        try:
            storage.require_private_root()
            path = storage.path(item.id)
            if not S_ISREG(path.lstat().st_mode):
                raise FileNotFoundError
            with Image.open(path, formats=["JPEG", "PNG"]) as image:
                image.draft("RGB", (240, 240))
                upright = ImageOps.exif_transpose(image)
                upright.thumbnail((240, 240))
                output = BytesIO()
                upright.convert("RGB").save(output, format="JPEG", quality=78)
                return output.getvalue()
        except (FileNotFoundError, Image.UnidentifiedImageError):
            raise LibraryNotFound("Resource photo unavailable") from None

    def create_text(self, resource_id: UUID, payload: TextItemCreate) -> ItemView:
        with self.db.begin():
            self._resource(resource_id, lock=True)
            item = ResourceItem(
                user_id=self.user_id,
                resource_id=resource_id,
                kind=ItemKind.TEXT,
                **payload.model_dump(),
            )
            self.db.add(item)
            self.db.flush()
            return ItemView.model_validate(item)

    def upload(
        self,
        resource_id: UUID,
        payload: ItemMetadata,
        storage: MediaStorage,
        source: BinaryIO,
        *,
        mime: str | None,
        name: str | None,
    ) -> ItemView:
        # Check ownership before decoding and recheck under lock before publishing.
        with self.db.begin():
            self._resource(resource_id)
        mime = mime_base(mime)
        voice = mime in VOICE_INPUTS and mime != "video/mp4"
        with storage.temporary() as path:
            media = storage.stage_upload(source, path, mime=mime, name=name, voice=voice)
            with self.db.begin():
                self._resource(resource_id, lock=True)
                item = ResourceItem(
                    user_id=self.user_id,
                    resource_id=resource_id,
                    kind=ItemKind.PHOTO if media.type == "image" else media.type,
                    filename=media.filename,
                    mime_type=media.mime,
                    size_bytes=media.size,
                    **payload.model_dump(),
                )
                self.db.add(item)
                self.db.flush()
                result = ItemView.model_validate(item)
                # Do not replace an existing private file. If the commit outcome is
                # unknown, retain the blob so a committed row cannot lose its media.
                storage.path(item.id).hardlink_to(media.path)
            return result

    def update_item(self, resource_id: UUID, item_id: UUID, payload: ItemUpdate) -> ItemView:
        with self.db.begin():
            resource = self._resource(resource_id, lock=True)
            item = self._item(resource_id, item_id)
            changes = payload.model_dump(exclude_unset=True)
            if "text" in changes and item.kind != ItemKind.TEXT:
                raise InvalidItemUpdate("Only text items can change their text")
            if "automatic_use" not in changes and (
                changes.get("text", item.text) != item.text
                or changes.get("language", item.language) != item.language
                or changes.get("visibility", item.visibility) == Visibility.INTERNAL
            ):
                changes["automatic_use"] = None
            use = changes.get("automatic_use")
            if use is not None and (
                changes.get("visibility", item.visibility) != Visibility.CUSTOMER_FACING
                or item.kind not in AUTOMATIC_KINDS[use]
                or (use == AutomaticUse.VEHICLE_PHOTO and resource.vehicle_model_id is None)
                or (
                    item.kind == ItemKind.TEXT
                    and (
                        not changes.get("language", item.language)
                        or len(changes.get("text", item.text) or "") > MAX_AUTOMATIC_TEXT_CHARS
                    )
                )
            ):
                raise InvalidItemUpdate(
                    "Automatic sending requires a matching customer-facing item. "
                    "Photos need a vehicle; text needs a language and at most 800 characters."
                )
            for field, value in changes.items():
                setattr(item, field, value)
            self.db.flush()
            return ItemView.model_validate(item)

    def delete_item(self, resource_id: UUID, item_id: UUID, storage: MediaStorage) -> None:
        with self.db.begin():
            self._resource(resource_id, lock=True)
            item = self._item(resource_id, item_id)
            is_media = item.kind != ItemKind.TEXT
            self.db.delete(item)
        if is_media:
            _remove_media(storage, item_id)
