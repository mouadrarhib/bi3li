from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


class ItemKind(StrEnum):
    TEXT = "text"
    AUDIO = "audio"
    PHOTO = "photo"
    VIDEO = "video"
    DOCUMENT = "document"


class Language(StrEnum):
    DARIJA = "darija"
    ARABIZI = "arabizi"
    FRENCH = "fr"


class Visibility(StrEnum):
    INTERNAL = "internal"
    CUSTOMER_FACING = "customer_facing"


class ResourceScope(StrEnum):
    GENERAL = "general"
    VEHICLE = "vehicle"


def validate_content(value: str) -> str:
    if "\0" in value or not value.strip():
        raise ValueError("Content must be non-blank and cannot contain null characters")
    return value


ShortName = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=100), AfterValidator(validate_content)
]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=200), AfterValidator(validate_content)
]
ItemText = Annotated[str, StringConstraints(max_length=10_000), AfterValidator(validate_content)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(validate_content)
]
Position = Annotated[int, Field(ge=0, le=2_147_483_647)]


class LibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Page(LibraryRequest):
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)


class VehicleFilters(Page):
    q: Title | None = None


class VehicleCreate(LibraryRequest):
    make: ShortName
    model: ShortName


class VehicleUpdate(LibraryRequest):
    make: ShortName | None = None
    model: ShortName | None = None
    archived: bool | None = None

    @field_validator("make", "model", "archived")
    @classmethod
    def require_value(cls, value: str | bool | None) -> str | bool:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class VehicleView(VehicleCreate):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    archived: bool
    cover_id: UUID | None


class ResourceCreate(LibraryRequest):
    title: Title
    category: ShortName
    description: Description | None = None
    vehicle_model_id: UUID | None = None


class ResourceUpdate(LibraryRequest):
    title: Title | None = None
    category: ShortName | None = None
    description: Description | None = None
    vehicle_model_id: UUID | None = None
    archived: bool | None = None
    favorite: bool | None = None

    @field_validator("title", "category", "archived", "favorite")
    @classmethod
    def require_value(cls, value: str | bool | None) -> str | bool:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class ResourceView(ResourceCreate):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    archived: bool
    favorite: bool


class CatalogResource(BaseModel):
    id: UUID
    title: str
    description: str
    vehicle_id: UUID | None
    vehicle: str | None


class ItemFilters(Page):
    kind: ItemKind | None = None
    language: Language | None = None
    visibility: Visibility | None = None


class ResourceFilters(ItemFilters):
    q: Title | None = None
    category: ShortName | None = None
    scope: ResourceScope | None = None
    vehicle_model_id: UUID | None = None
    favorites_only: bool = False
    archived: bool | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> "ResourceFilters":
        if self.scope == ResourceScope.GENERAL and self.vehicle_model_id is not None:
            raise ValueError("General resources cannot have a vehicle model")
        return self


class PickerFilters(ResourceFilters):
    conversation_id: UUID | None = None
    recent_only: bool = False
    resource_id: UUID | None = None


class PickerVehicle(LibraryRequest):
    vehicle_model_id: UUID | None


class ItemMetadata(LibraryRequest):
    title: Title | None = None
    language: Language | None = None
    visibility: Visibility = Visibility.INTERNAL
    position: Position = 0


class TextItemCreate(ItemMetadata):
    text: ItemText


class ItemUpdate(LibraryRequest):
    title: Title | None = None
    language: Language | None = None
    visibility: Visibility | None = None
    position: Position | None = None
    text: ItemText | None = None

    @field_validator("visibility", "position", "text")
    @classmethod
    def require_value(cls, value: Visibility | int | str | None) -> Visibility | int | str:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class ItemView(ItemMetadata):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    resource_id: UUID
    kind: ItemKind
    text: str | None
    mime_type: str | None
    filename: str | None
    size_bytes: int | None
    created_at: datetime


class PickerItemView(BaseModel):
    resource: ResourceView
    item: ItemView
    last_sent_at: datetime | None = None


class PickerGroupView(BaseModel):
    resource: ResourceView
    item_count: int
    photo_count: int
