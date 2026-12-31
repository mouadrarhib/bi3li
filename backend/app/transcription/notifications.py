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

from app.assistance.queries import ASSISTANCE_CHANNEL
from app.core.config import DatabaseSettings
from app.customer_intelligence.queries import FICHE_CHANNEL
from app.db.session import get_session_factory
from app.notifications.queries import NOTIFICATIONS_CHANNEL as COMMERCIAL_CHANNEL
from app.operations.telemetry import Heartbeat
from app.realtime.manager import connection_manager
from app.realtime.schemas import (
    AssistanceEvent,
    AssistanceEventData,
    ConversationEventData,
    FicheEvent,
    FicheEventData,
    NotificationsEvent,
    PreparationEvent,
    TranscriptionEvent,
    TranscriptionEventData,
)
from app.reply_suggestions.queries import NOTIFICATION_CHANNEL as PREPARATION_CHANNEL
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


def relay_preparation_notification(payload: str) -> None:
    try:
        user, conversation = payload.split(":")
        user_id, conversation_id = UUID(user), UUID(conversation)
    except ValueError:
        return
    connection_manager.publish(
        user_id,
        PreparationEvent(data=ConversationEventData(conversation_id=conversation_id)),
    )


def relay_fiche_notification(payload: str) -> None:
    try:
        user, conversation, revision = payload.split(":")
        user_id = UUID(user)
        data = FicheEventData(conversation_id=UUID(conversation), revision=int(revision))
    except ValueError:
        return
    connection_manager.publish(user_id, FicheEvent(data=data))


def relay_assistance_notification(payload: str) -> None:
    try:
        user, conversation, revision = payload.split(":")
        user_id = UUID(user)
        data = AssistanceEventData(conversation_id=UUID(conversation), revision=int(revision))
    except ValueError:
        return
    connection_manager.publish(user_id, AssistanceEvent(data=data))


def relay_commercial_notification(payload: str) -> None:
    try:
        user_id = UUID(payload)
    except ValueError:
        return
    connection_manager.publish(user_id, NotificationsEvent())


def _listen(
    stop: Event,
    *,
    transcriptions: bool = True,
    preparations: bool = False,
    fiches: bool = False,
    assistance: bool = False,
    commercial_notifications: bool = False,
) -> None:
    channels = {}
    if transcriptions:
        channels[NOTIFICATION_CHANNEL] = relay_transcription_notification
    if preparations:
        channels[PREPARATION_CHANNEL] = relay_preparation_notification
    if fiches:
        channels[FICHE_CHANNEL] = relay_fiche_notification
    if assistance:
        channels[ASSISTANCE_CHANNEL] = relay_assistance_notification
    if commercial_notifications:
        channels[COMMERCIAL_CHANNEL] = relay_commercial_notification
    reconnecting = False
    heartbeat = Heartbeat("event-relay")
    while not stop.is_set():
        try:
            connect_args = DatabaseSettings().url.translate_connect_args(
                username="user", database="dbname"
            )
            with psycopg.connect(**connect_args, autocommit=True, connect_timeout=3) as connection:
                for channel in channels:
                    connection.execute(sql.SQL("LISTEN {}").format(sql.Identifier(channel)))
                if reconnecting and not stop.is_set():
                    connection_manager.require_resync()
                reconnecting = False
                while not stop.is_set():
                    heartbeat.beat()
                    for notification in connection.notifies(timeout=1):
                        if stop.is_set():
                            break
                        relay = channels.get(notification.channel)
                        if relay is not None:
                            relay(notification.payload)
        except (psycopg.Error, SQLAlchemyError, ValidationError):
            reconnecting = True
            logger.warning("Database notifications unavailable. Reconnecting.")
            stop.wait(2)


@asynccontextmanager
async def transcription_notifications_lifespan(
    enabled: bool,
    *,
    preparations: bool = False,
    fiches: bool = False,
    assistance: bool = False,
    commercial_notifications: bool = False,
) -> AsyncIterator[None]:
    if not enabled and not preparations and not fiches and not assistance and not commercial_notifications:
        yield
        return
    stop = Event()
    task = asyncio.create_task(
        asyncio.to_thread(
            _listen,
            stop,
            transcriptions=enabled,
            preparations=preparations,
            fiches=fiches,
            assistance=assistance,
            commercial_notifications=commercial_notifications,
        )
    )
    try:
        yield
    finally:
        stop.set()
        await task
