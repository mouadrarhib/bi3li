from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings, require_csrf_origin
from app.auth.models import UserSession
from app.auth.service import InvalidSessionError, authorize_device_session
from app.core.config import AuthSettings
from app.db.session import get_db
from app.notifications import push_queries
from app.notifications.push_schemas import (
    DeviceLookup,
    DeviceMutation,
    DeviceStatus,
    DeviceSubscription,
    PushLookup,
    PushTarget,
)
from app.notifications.push_service import get_vapid

router = APIRouter(
    prefix="/api/v1/notifications/push", tags=["notifications"],
    dependencies=[Depends(require_csrf_origin)],
)
NO_STORE = {"Cache-Control": "no-store"}


@dataclass
class DeviceSession:
    db: Session
    settings: AuthSettings
    token: str | None
    write: bool

    @contextmanager
    def authorize(self) -> Iterator[tuple[Session, UserSession]]:
        try:
            with self.db.begin():
                session = authorize_device_session(
                    self.db, self.token, self.settings.session_idle_timeout_seconds,
                    write=self.write,
                )
                yield self.db, session
        except InvalidSessionError:
            raise HTTPException(401, "Authentication required", headers=NO_STORE) from None
        except SQLAlchemyError:
            raise HTTPException(503, "Mobile notifications unavailable", headers=NO_STORE) from None


def device_context(
    request: Request, db: Annotated[Session, Depends(get_db)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> DeviceSession:
    return DeviceSession(db, settings, token, request.method in {"PUT", "DELETE"})


DeviceContext = Annotated[DeviceSession, Depends(device_context)]


@router.post("/status")
def device_status(payload: DeviceLookup, response: Response, device: DeviceContext) -> DeviceStatus:
    with device.authorize() as (db, session):
        response.headers.update(NO_STORE)
        vapid = get_vapid()
        return DeviceStatus(
            enabled=push_queries.device_enabled(db, session, payload.endpoint),
            public_key=vapid.public_key if vapid else None,
            user_id=session.user_id, session_id=session.id,
        )


@router.put("/subscription", status_code=204)
def enable_push(payload: DeviceSubscription, device: DeviceContext) -> Response:
    with device.authorize() as (db, session):
        if session.id != payload.session_id:
            raise HTTPException(401, "Authentication required", headers=NO_STORE)
        if get_vapid() is None:
            raise HTTPException(503, "Mobile notifications unavailable", headers=NO_STORE)
        if payload.expires_at is not None and payload.expires_at <= datetime.now(UTC):
            raise HTTPException(422, "Expired push subscription", headers=NO_STORE)
        if not push_queries.subscribe(db, session, payload):
            raise HTTPException(409, "Cannot register this subscription", headers=NO_STORE)
    return Response(status_code=204, headers=NO_STORE)


@router.delete("/subscription", status_code=204)
def disable_push(payload: DeviceMutation, device: DeviceContext) -> Response:
    with device.authorize() as (db, session):
        if session.id != payload.session_id:
            raise HTTPException(401, "Authentication required", headers=NO_STORE)
        push_queries.unsubscribe(db, session, payload.endpoint)
    return Response(status_code=204, headers=NO_STORE)


@router.post("/target")
def push_target(payload: PushLookup, response: Response, device: DeviceContext) -> PushTarget:
    with device.authorize() as (db, session):
        result = push_queries.resolve(db, session, payload)
        if result is None:
            raise HTTPException(404, "Notification unavailable", headers=NO_STORE)
    response.headers.update(NO_STORE)
    return result
