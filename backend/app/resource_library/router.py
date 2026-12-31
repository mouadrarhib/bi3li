from collections.abc import AsyncIterator, Awaitable, Callable
from stat import S_ISREG
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.core.admission import limit_expensive
from app.core.config import MediaSettings
from app.db.session import get_db
from app.resource_library.schemas import (
    ApprovalGroup,
    BulkApproval,
    BulkApprovalResult,
    ItemFilters,
    ItemMetadata,
    ItemUpdate,
    ItemView,
    Language,
    PickerFilters,
    PickerGroupView,
    PickerItemView,
    PickerVehicle,
    Position,
    ResourceCreate,
    ResourceFilters,
    ResourceUpdate,
    ResourceView,
    TextItemCreate,
    Title,
    VehicleCreate,
    VehicleFilters,
    VehicleUpdate,
    VehicleView,
    Visibility,
)
from app.resource_library.service import InvalidItemUpdate, LibraryNotFound, ResourceLibrary
from app.whatsapp.media import (
    FORMATS,
    MAX_MULTIPART_BYTES,
    InvalidMedia,
    MediaStorage,
    MediaTooLarge,
    safe_filename,
)
from app.whatsapp.media_dependencies import get_media_storage
from app.whatsapp.voice import InvalidVoice, VoiceProcessingUnavailable

NO_STORE = {"Cache-Control": "no-store"}
PREVIEW_HEADERS = {**NO_STORE, "X-Content-Type-Options": "nosniff"}
MAX_JSON_BYTES = 128 * 1024
MAX_COVER_BYTES = FORMATS["image/jpeg"].limit + 64 * 1024


class BoundedLibraryRequest(Request):
    max_body_bytes = MAX_JSON_BYTES

    async def stream(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in super().stream():
            size += len(chunk)
            if size > self.max_body_bytes:
                raise HTTPException(413, "Resource library request too large", headers=NO_STORE)
            yield chunk


class LibraryRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            bounded = BoundedLibraryRequest(request.scope, receive=request.receive)
            if self.name == "upload_item":
                bounded.max_body_bytes = min(
                    MAX_MULTIPART_BYTES, MediaSettings().max_upload_bytes + 64 * 1024
                )
            elif self.name == "upload_cover":
                bounded.max_body_bytes = min(
                    MAX_COVER_BYTES, MediaSettings().max_upload_bytes + 64 * 1024
                )
            try:
                response = await handler(bounded)
            except (RequestValidationError, ValidationError):
                raise HTTPException(
                    422, "Invalid resource library request", headers=NO_STORE
                ) from None
            except LibraryNotFound as error:
                raise HTTPException(404, str(error), headers=NO_STORE) from None
            except (InvalidItemUpdate, InvalidVoice) as error:
                raise HTTPException(422, str(error), headers=NO_STORE) from None
            except MediaTooLarge:
                raise HTTPException(
                    413, "File exceeds the media size limit", headers=NO_STORE
                ) from None
            except InvalidMedia as error:
                raise HTTPException(415, str(error), headers=NO_STORE) from None
            except (OSError, VoiceProcessingUnavailable):
                raise HTTPException(503, "Media storage unavailable", headers=NO_STORE) from None
            except SQLAlchemyError as error:
                raise storage_error(error, deleting_vehicle=self.name == "delete_vehicle") from None
            except StarletteHTTPException as error:
                error.headers = {**(error.headers or {}), **NO_STORE}
                raise
            response.headers.update(NO_STORE)
            return response

        return handle


def storage_error(error: SQLAlchemyError, *, deleting_vehicle: bool) -> HTTPException:
    if isinstance(error, IntegrityError):
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint == "uq_vehicle_models_owner_name":
            return HTTPException(409, "Vehicle model already exists", headers=NO_STORE)
        if constraint == "fk_resources_owned_vehicle_model":
            if deleting_vehicle:
                return HTTPException(409, "Vehicle model is still in use", headers=NO_STORE)
            return HTTPException(404, "Vehicle model not found", headers=NO_STORE)
    return HTTPException(503, "Resource library storage unavailable", headers=NO_STORE)


router = APIRouter(prefix="/api/v1", tags=["resource library"], route_class=LibraryRoute)


def get_library(
    user: Annotated[UserProfile, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
) -> ResourceLibrary:
    return ResourceLibrary(db, user.id)


Library = Annotated[ResourceLibrary, Depends(get_library)]
Storage = Annotated[MediaStorage, Depends(get_media_storage)]


@router.get("/vehicle-models")
def list_vehicles(
    filters: Annotated[VehicleFilters, Query()], library: Library
) -> list[VehicleView]:
    return library.list_vehicles(filters)


@router.post("/vehicle-models", status_code=201)
def create_vehicle(payload: VehicleCreate, library: Library) -> VehicleView:
    return library.create_vehicle(payload)


@router.get("/vehicle-models/{vehicle_id}")
def get_vehicle(vehicle_id: UUID, library: Library) -> VehicleView:
    return library.get_vehicle(vehicle_id)


@router.patch("/vehicle-models/{vehicle_id}")
def update_vehicle(vehicle_id: UUID, payload: VehicleUpdate, library: Library) -> VehicleView:
    return library.update_vehicle(vehicle_id, payload)


@router.delete("/vehicle-models/{vehicle_id}", status_code=204)
def delete_vehicle(vehicle_id: UUID, library: Library, storage: Storage) -> None:
    library.delete_vehicle(vehicle_id, storage)


@router.post("/vehicle-models/{vehicle_id}/cover", dependencies=[Depends(limit_expensive)])
def upload_cover(
    vehicle_id: UUID, library: Library, storage: Storage, file: Annotated[UploadFile, File()]
) -> VehicleView:
    return library.upload_cover(vehicle_id, storage, file.file, mime=file.content_type)


@router.delete("/vehicle-models/{vehicle_id}/cover")
def delete_cover(vehicle_id: UUID, library: Library, storage: Storage) -> VehicleView:
    return library.delete_cover(vehicle_id, storage)


@router.get("/vehicle-models/{vehicle_id}/cover", response_class=FileResponse)
def preview_cover(vehicle_id: UUID, library: Library, storage: Storage) -> FileResponse:
    cover_id, mime = library.get_cover(vehicle_id)
    return media_preview(storage, cover_id, mime, f"cover{FORMATS[mime].extension}")


@router.get("/resources")
def list_resources(
    filters: Annotated[ResourceFilters, Query()], library: Library
) -> list[ResourceView]:
    return library.list_resources(filters)


@router.post("/resources", status_code=201)
def create_resource(payload: ResourceCreate, library: Library) -> ResourceView:
    return library.create_resource(payload)


@router.get("/resources/picker")
def picker_items(
    filters: Annotated[PickerFilters, Query()], library: Library
) -> list[PickerItemView]:
    return library.list_picker_items(filters)


@router.get("/resources/picker/groups")
def picker_groups(
    filters: Annotated[PickerFilters, Query()], library: Library
) -> list[PickerGroupView]:
    return library.list_picker_groups(filters)


@router.get("/resources/picker/{conversation_id}/vehicle")
def get_picker_vehicle(conversation_id: UUID, library: Library) -> PickerVehicle:
    return PickerVehicle(vehicle_model_id=library.get_picker_vehicle(conversation_id))


@router.patch("/resources/picker/{conversation_id}/vehicle")
def save_picker_vehicle(
    conversation_id: UUID, payload: PickerVehicle, library: Library
) -> PickerVehicle:
    library.save_picker_vehicle(conversation_id, payload.vehicle_model_id)
    return payload


@router.get("/resources/automatic-approval")
def list_approval_groups(library: Library) -> list[ApprovalGroup]:
    return library.approval_groups()


@router.post("/resources/automatic-approval")
def approve_items(payload: BulkApproval, library: Library) -> BulkApprovalResult:
    return BulkApprovalResult(approved_count=library.approve_items(payload.choices))


@router.get("/resources/{resource_id}")
def get_resource(resource_id: UUID, library: Library) -> ResourceView:
    return library.get_resource(resource_id)


@router.patch("/resources/{resource_id}")
def update_resource(resource_id: UUID, payload: ResourceUpdate, library: Library) -> ResourceView:
    return library.update_resource(resource_id, payload)


@router.delete("/resources/{resource_id}", status_code=204)
def delete_resource(resource_id: UUID, library: Library, storage: Storage) -> None:
    library.delete_resource(resource_id, storage)


@router.get("/resources/{resource_id}/items")
def list_items(
    resource_id: UUID, filters: Annotated[ItemFilters, Query()], library: Library
) -> list[ItemView]:
    return library.list_items(resource_id, filters)


@router.post("/resources/{resource_id}/items", status_code=201)
def create_text_item(resource_id: UUID, payload: TextItemCreate, library: Library) -> ItemView:
    return library.create_text(resource_id, payload)


@router.post("/resources/{resource_id}/items/approve-photos")
def approve_vehicle_photos(resource_id: UUID, library: Library) -> BulkApprovalResult:
    return BulkApprovalResult(approved_count=library.approve_vehicle_photos(resource_id))


@router.post(
    "/resources/{resource_id}/items/upload", status_code=201, dependencies=[Depends(limit_expensive)]
)
def upload_item(
    resource_id: UUID,
    library: Library,
    storage: Storage,
    file: Annotated[UploadFile, File()],
    title: Annotated[Title | None, Form()] = None,
    language: Annotated[Language | None, Form()] = None,
    visibility: Annotated[Visibility, Form()] = Visibility.INTERNAL,
    position: Annotated[Position, Form()] = 0,
) -> ItemView:
    return library.upload(
        resource_id,
        ItemMetadata(title=title, language=language, visibility=visibility, position=position),
        storage,
        file.file,
        mime=file.content_type,
        name=file.filename,
    )


@router.get("/resources/{resource_id}/items/{item_id}")
def get_item(resource_id: UUID, item_id: UUID, library: Library) -> ItemView:
    return library.get_item(resource_id, item_id)


@router.patch("/resources/{resource_id}/items/{item_id}")
def update_item(
    resource_id: UUID, item_id: UUID, payload: ItemUpdate, library: Library
) -> ItemView:
    return library.update_item(resource_id, item_id, payload)


@router.delete("/resources/{resource_id}/items/{item_id}", status_code=204)
def delete_item(resource_id: UUID, item_id: UUID, library: Library, storage: Storage) -> None:
    library.delete_item(resource_id, item_id, storage)


@router.get(
    "/resources/{resource_id}/items/{item_id}/preview",
    response_class=Response,
    responses={
        200: {
            "description": "Item content; PDFs are served as attachments",
            "content": {
                "text/plain": {},
                **{mime: {"schema": {"type": "string", "format": "binary"}} for mime in FORMATS},
            },
        }
    },
)
def preview_item(
    resource_id: UUID, item_id: UUID, library: Library, storage: Storage, download: bool = False
) -> Response:
    item = library.get_item(resource_id, item_id)
    if item.text is not None:
        headers = dict(PREVIEW_HEADERS)
        if download:
            headers["Content-Disposition"] = 'attachment; filename="resource.txt"'
        return PlainTextResponse(item.text, headers=headers)
    return media_preview(storage, item.id, item.mime_type, item.filename, download=download)


@router.get(
    "/resources/{resource_id}/items/{item_id}/thumbnail", response_class=Response,
    dependencies=[Depends(limit_expensive)],
)
def photo_thumbnail(
    resource_id: UUID, item_id: UUID, library: Library, storage: Storage
) -> Response:
    return Response(
        library.photo_thumbnail(resource_id, item_id, storage),
        media_type="image/jpeg",
        headers=PREVIEW_HEADERS,
    )


def media_preview(
    storage: MediaStorage,
    media_id: UUID,
    mime: str | None,
    filename: str | None,
    *,
    download: bool = False,
) -> FileResponse:
    path = storage.path(media_id)
    if not mime or not storage.allows(mime):
        raise LibraryNotFound("Resource media unavailable")
    try:
        storage.require_private_root()
        file_stat = path.lstat()
        if not S_ISREG(file_stat.st_mode):
            raise FileNotFoundError
    except FileNotFoundError:
        raise LibraryNotFound("Resource media unavailable") from None
    return FileResponse(
        path,
        media_type=mime,
        filename=safe_filename(filename, mime),
        stat_result=file_stat,
        content_disposition_type="attachment"
        if download or mime == "application/pdf"
        else "inline",
        headers=PREVIEW_HEADERS,
    )
