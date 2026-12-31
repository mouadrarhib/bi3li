import asyncio
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.auth.dependencies import SESSION_COOKIE, get_auth_settings, has_trusted_origin
from app.auth.service import InvalidSessionError, check_session
from app.core.config import AuthSettings
from app.db.session import get_session_factory
from app.realtime.manager import (
    ConnectionLimitReached,
    ConnectionManager,
    Subscription,
    get_connection_manager,
)

router = APIRouter()
SESSION_RECHECK_SECONDS = 15
SEND_TIMEOUT_SECONDS = 5


def _check_socket_session(token: str, idle_timeout_seconds: int) -> tuple[UUID, datetime]:
    factory = get_session_factory()
    with factory() as db:
        return check_session(db, token, idle_timeout_seconds)


async def _send_events(
    websocket: WebSocket,
    subscription: Subscription,
    *,
    token: str,
    idle_timeout_seconds: int,
    user_id: UUID,
    deadline: datetime,
) -> int | None:
    incoming = asyncio.create_task(websocket.receive())
    outgoing = asyncio.create_task(subscription.next_event())
    try:
        while True:
            remaining = (deadline - datetime.now(UTC)).total_seconds()
            await asyncio.wait(
                (incoming, outgoing),
                timeout=max(0, min(SESSION_RECHECK_SECONDS, remaining)),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if incoming.done():
                # Uvicorn handles native ping/pong frames. Clients send no app messages.
                return None if incoming.result()["type"] == "websocket.disconnect" else 1008

            event = outgoing.result() if outgoing.done() else None
            if outgoing.done() and event is None:
                return 1013

            checked_user_id, deadline = await run_in_threadpool(
                _check_socket_session, token, idle_timeout_seconds
            )
            if checked_user_id != user_id:
                return 1008
            if event is not None:
                if deadline <= datetime.now(UTC):
                    return 1008
                async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                    await websocket.send_json(event.model_dump(mode="json"))
                outgoing = asyncio.create_task(subscription.next_event())
    finally:
        incoming.cancel()
        outgoing.cancel()
        await asyncio.gather(incoming, outgoing, return_exceptions=True)


@router.websocket("/api/v1/ws")
async def realtime_socket(
    websocket: WebSocket,
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    manager: Annotated[ConnectionManager, Depends(get_connection_manager)],
) -> None:
    token = websocket.cookies.get(SESSION_COOKIE)
    if not token or not has_trusted_origin(websocket, settings):
        await websocket.close(code=1008)
        return

    idle_timeout = settings.session_idle_timeout_seconds
    try:
        user_id, deadline = await run_in_threadpool(_check_socket_session, token, idle_timeout)
        with manager.subscribe(user_id) as subscription:
            await websocket.accept()
            close_code = await _send_events(
                websocket,
                subscription,
                token=token,
                idle_timeout_seconds=idle_timeout,
                user_id=user_id,
                deadline=deadline,
            )
    except InvalidSessionError:
        close_code = 1008
    except (SQLAlchemyError, ValidationError):
        close_code = 1011
    except (ConnectionLimitReached, TimeoutError):
        close_code = 1013
    except (WebSocketDisconnect, OSError):
        return
    if close_code is not None:
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await websocket.close(code=close_code)
        except (WebSocketDisconnect, OSError, TimeoutError):
            pass
