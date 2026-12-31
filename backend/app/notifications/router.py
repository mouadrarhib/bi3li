from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_current_user
from app.auth.schemas import UserProfile
from app.conversations.pagination import InvalidCursor
from app.db.session import get_session_factory
from app.notifications import queries
from app.notifications.schemas import (
    NotificationCount,
    NotificationFilters,
    NotificationPage,
    NotificationRead,
)
from app.notifications.service import read_page

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
NO_STORE = {"Cache-Control": "no-store"}
CurrentUser = Annotated[UserProfile, Depends(get_current_user)]
Sessions = Annotated[sessionmaker[Session], Depends(get_session_factory)]


def storage_unavailable() -> HTTPException:
    return HTTPException(503, "Notifications unavailable", headers=NO_STORE)


@router.get("")
def list_notifications(
    filters: Annotated[NotificationFilters, Query()], response: Response,
    user: CurrentUser, sessions: Sessions,
) -> NotificationPage:
    response.headers.update(NO_STORE)
    try:
        return read_page(sessions, user.id, filters)
    except InvalidCursor:
        raise HTTPException(422, "Invalid notification cursor", headers=NO_STORE) from None
    except SQLAlchemyError:
        raise storage_unavailable() from None


@router.get("/unread")
def get_unread_count(
    response: Response, user: CurrentUser, sessions: Sessions,
    account_id: UUID | None = None,
) -> NotificationCount:
    response.headers.update(NO_STORE)
    try:
        with sessions() as db:
            return NotificationCount(unread=queries.unread_count(db, user.id, account_id))
    except SQLAlchemyError:
        raise storage_unavailable() from None


@router.post("/read-all", status_code=204)
def set_all_read(user: CurrentUser, sessions: Sessions, account_id: UUID | None = None) -> Response:
    try:
        with sessions.begin() as db:
            queries.mark_all_read(db, user.id, account_id)
    except SQLAlchemyError:
        raise storage_unavailable() from None
    return Response(status_code=204, headers=NO_STORE)


@router.patch("/{notification_id}", status_code=204)
def set_read(
    notification_id: UUID, payload: NotificationRead, user: CurrentUser, sessions: Sessions,
) -> Response:
    try:
        with sessions.begin() as db:
            if not queries.mark_read(db, user.id, notification_id, payload.read):
                raise HTTPException(404, "Notification not found", headers=NO_STORE)
    except SQLAlchemyError:
        raise storage_unavailable() from None
    return Response(status_code=204, headers=NO_STORE)
