import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger
from threading import Event
from uuid import UUID

import psycopg
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DatabaseSettings
from app.db.session import get_session_factory
from app.realtime.manager import connection_manager
from app.realtime.schemas import TranscriptionEvent, TranscriptionEventData
from app.transcription.queries import NOTIFICATION_CHANNEL, get_terminal_transcription

logger = getLogger(__name__)


def relay_transcription_notification(payload: str) -> None:
    try:
        transcription_id = UUID(payload)
    except ValueError:
        return

    factory = get_session_factory()
    with factory() as db:
        row = get_terminal_transcription(db, transcription_id)
        if row is None:
            return
        user_id, conversation_id, message_id, attachment_id, status = row
    event = TranscriptionEvent(
        type="transcription.completed" if status == "completed" else "transcription.failed",
        data=TranscriptionEventData(
            conversation_id=conversation_id,
            message_id=message_id,
            attachment_id=attachment_id,
            transcription_id=transcription_id,
        ),
    )
    connection_manager.publish(user_id, event)


def _listen(stop: Event) -> None:
    reconnecting = False
    while not stop.is_set():
        try:
            connect_args = DatabaseSettings().url.translate_connect_args(
                username="user", database="dbname"
            )
            with psycopg.connect(**connect_args, autocommit=True, connect_timeout=3) as connection:
                connection.execute(
                    sql.SQL("LISTEN {}").format(sql.Identifier(NOTIFICATION_CHANNEL))
                )
                if reconnecting and not stop.is_set():
                    connection_manager.require_resync()
                reconnecting = False
                while not stop.is_set():
                    for notification in connection.notifies(timeout=1):
                        if stop.is_set():
                            break
                        relay_transcription_notification(notification.payload)
        except (psycopg.Error, SQLAlchemyError, ValidationError):
            reconnecting = True
            logger.warning("Transcription notifications unavailable. Reconnecting.")
            stop.wait(2)


@asynccontextmanager
async def transcription_notifications_lifespan(enabled: bool) -> AsyncIterator[None]:
    if not enabled:
        yield
        return
    stop = Event()
    task = asyncio.create_task(asyncio.to_thread(_listen, stop))
    try:
        yield
    finally:
        stop.set()
        await task
