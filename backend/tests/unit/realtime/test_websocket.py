import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.auth.dependencies import get_auth_settings
from app.auth.service import InvalidSessionError
from app.core.config import AuthSettings
from app.main import app
from app.realtime.manager import ConnectionManager, get_connection_manager
from app.realtime.schemas import MessageEvent, MessageEventData

pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]
ORIGIN = "http://localhost:5173"


@asynccontextmanager
async def socket(*, token: str | None = "test-tab-one", origins: tuple[str, ...] = (ORIGIN,)):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    headers = [(b"origin", origin.encode()) for origin in origins]
    if token is not None:
        headers.append((b"cookie", f"bi3li_session={token}".encode()))
    scope = {
        "type": "websocket",
        "scheme": "ws",
        "path": "/api/v1/ws",
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "subprotocols": [],
    }
    incoming.put_nowait({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))

    async def receive():
        return await asyncio.wait_for(outgoing.get(), timeout=2)

    try:
        yield receive, incoming
    finally:
        if not task.done():
            incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, timeout=2)


@pytest.fixture
def realtime():
    manager = ConnectionManager()
    users = {
        "test-tab-one": uuid4(),
        "test-other-user": uuid4(),
    }
    users["test-tab-two"] = users["test-tab-one"]

    def validate(token, _idle_timeout):
        if token not in users:
            raise InvalidSessionError
        return users[token], datetime.now(UTC) + timedelta(minutes=1)

    with (
        patch.dict(
            app.dependency_overrides,
            {
                get_connection_manager: lambda: manager,
                get_auth_settings: lambda: AuthSettings(
                    _env_file=None, csrf_trusted_origins=[ORIGIN]
                ),
            },
        ),
        patch("app.realtime.router._check_socket_session", side_effect=validate) as check,
    ):
        yield manager, users, check


@pytest.mark.parametrize(
    ("token", "origins", "checks"),
    [
        (None, (ORIGIN,), 0),
        ("invalid", (ORIGIN,), 1),
        ("test-tab-one", (), 0),
        ("test-tab-one", ("https://untrusted.example",), 0),
        ("test-tab-one", ("null",), 0),
        ("test-tab-one", (ORIGIN, ORIGIN), 0),
    ],
)
async def test_requires_session_cookie_and_one_trusted_origin(realtime, token, origins, checks):
    manager, _, check = realtime

    async with socket(token=token, origins=origins) as (receive, _):
        assert (await receive()) == {"type": "websocket.close", "code": 1008, "reason": ""}

    assert not manager._subscriptions
    assert check.call_count == checks


def new_event() -> MessageEvent:
    return MessageEvent(
        type="message.received",
        data=MessageEventData(conversation_id=uuid4(), message_id=uuid4(), status="received"),
    )


async def test_fans_out_to_tabs_from_a_worker_thread_and_isolates_other_users(realtime):
    manager, users, _ = realtime
    async with (
        socket() as (first, _),
        socket(token="test-tab-two") as (second, _),
        socket(token="test-other-user") as (other, _),
    ):
        for receive in (first, second, other):
            assert (await receive())["type"] == "websocket.accept"

        event, other_event = new_event(), new_event()
        await asyncio.to_thread(manager.publish, users["test-tab-one"], event)
        await asyncio.to_thread(manager.publish, users["test-other-user"], other_event)

        for receive, expected in ((first, event), (second, event), (other, other_event)):
            frame = await receive()
            assert frame["type"] == "websocket.send"
            assert json.loads(frame["text"]) == expected.model_dump(mode="json")

    assert not manager._subscriptions


async def test_revoked_socket_closes_before_delivering_a_queued_event(realtime):
    manager, users, _ = realtime
    async with socket() as (receive, _):
        assert (await receive())["type"] == "websocket.accept"
        user_id = users.pop("test-tab-one")
        manager.publish(user_id, new_event())
        assert (await receive())["code"] == 1008

    assert not manager._subscriptions


async def test_idle_socket_is_rechecked_without_incoming_frames(realtime):
    manager, users, check = realtime
    check.side_effect = [
        (users["test-tab-one"], datetime.now(UTC) + timedelta(minutes=1)),
        InvalidSessionError(),
    ]
    with patch("app.realtime.router.SESSION_RECHECK_SECONDS", 0):
        async with socket() as (receive, _):
            assert (await receive())["type"] == "websocket.accept"
            assert (await receive())["code"] == 1008

    assert check.call_count == 2
    assert not manager._subscriptions


async def test_client_messages_are_rejected_and_subscription_is_removed(realtime):
    manager, _, _ = realtime
    async with socket() as (receive, incoming):
        assert (await receive())["type"] == "websocket.accept"
        incoming.put_nowait({"type": "websocket.receive", "text": '{"type":"subscribe"}'})
        assert (await receive())["code"] == 1008

    assert not manager._subscriptions


async def test_slow_subscription_closes_on_overflow():
    manager = ConnectionManager(queue_capacity=1)
    user_id = uuid4()
    with manager.subscribe(user_id) as connection:
        manager.publish(user_id, new_event())
        manager.publish(user_id, new_event())

        assert await asyncio.wait_for(connection.next_event(), timeout=1) is None

    assert not manager._subscriptions


async def test_notification_recovery_reconnects_clients_to_refresh_history(realtime):
    manager, _, _ = realtime
    async with socket() as (receive, _):
        assert (await receive())["type"] == "websocket.accept"

        await asyncio.to_thread(manager.require_resync)

        assert (await receive())["code"] == 1013

    assert not manager._subscriptions
