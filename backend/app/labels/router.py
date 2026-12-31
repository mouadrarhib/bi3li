from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.db.session import get_db
from app.labels.schemas import LabelCatalogEntry, LabelCreate, LabelDetails, LabelID, LabelUpdate
from app.labels.service import ContactNotFound, CustomerLabels, LabelNotFound, SystemLabelImmutable

NO_STORE = {"Cache-Control": "no-store"}


class BoundedLabelRequest(Request):
    async def stream(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in super().stream():
            size += len(chunk)
            if size > 4096:
                raise HTTPException(413, "Label request too large")
            yield chunk


class LabelRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(
                    BoundedLabelRequest(request.scope, receive=request.receive)
                )
            except StarletteHTTPException as error:
                error.headers = {**(error.headers or {}), **NO_STORE}
                raise
            except RequestValidationError:
                raise HTTPException(422, "Invalid label request", headers=NO_STORE) from None
            except SystemLabelImmutable:
                raise HTTPException(409, "System label is immutable", headers=NO_STORE) from None
            except LabelNotFound:
                raise HTTPException(404, "Label not found", headers=NO_STORE) from None
            except ContactNotFound:
                raise HTTPException(404, "Contact not found", headers=NO_STORE) from None
            except SQLAlchemyError as error:
                if isinstance(error, IntegrityError):
                    constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
                    if constraint == "uq_customer_labels_owner_name":
                        raise HTTPException(
                            409, "Label name already exists", headers=NO_STORE
                        ) from None
                    if constraint == "ck_customer_labels_reserved_name":
                        raise HTTPException(
                            409, "Label name is reserved", headers=NO_STORE
                        ) from None
                raise HTTPException(503, "Label storage unavailable", headers=NO_STORE) from None
            response.headers.update(NO_STORE)
            return response

        return handle


router = APIRouter(prefix="/api/v1", tags=["labels"], route_class=LabelRoute)


def get_labels(
    user: Annotated[UserProfile, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
) -> CustomerLabels:
    return CustomerLabels(db, user.id)


Labels = Annotated[CustomerLabels, Depends(get_labels)]


@router.get("/labels")
def list_labels(labels: Labels, account_id: UUID | None = None) -> list[LabelCatalogEntry]:
    return labels.list(account_id=account_id)


@router.post("/labels", status_code=201)
def create_label(payload: LabelCreate, labels: Labels) -> LabelDetails:
    return labels.create(payload)


@router.patch("/labels/{label_id}")
def update_label(label_id: LabelID, payload: LabelUpdate, labels: Labels) -> LabelDetails:
    return labels.update(label_id, payload)


@router.delete("/labels/{label_id}", status_code=204)
def delete_label(label_id: LabelID, labels: Labels) -> None:
    labels.delete(label_id)


@router.put("/contacts/{contact_id}/labels/{label_id}", status_code=204)
def assign_label(contact_id: UUID, label_id: LabelID, labels: Labels) -> None:
    labels.set_assignment(contact_id, label_id, assigned=True)


@router.delete("/contacts/{contact_id}/labels/{label_id}", status_code=204)
def remove_label(contact_id: UUID, label_id: LabelID, labels: Labels) -> None:
    labels.set_assignment(contact_id, label_id, assigned=False)
