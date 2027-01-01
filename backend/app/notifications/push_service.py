import asyncio
import json
import re
from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from logging import getLogger
from time import monotonic
from uuid import UUID

import requests
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid, VapidException
from pywebpush import WebPushException, webpush
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AuthSettings, PushSettings
from app.db.session import get_session_factory
from app.notifications import push_queries
from app.notifications.push_models import PushSubscription
from app.notifications.push_schemas import valid_endpoint

logger = getLogger(__name__)
SendPush = Callable[[PushSubscription, UUID], int]


@dataclass(frozen=True)
class VapidConfig:
    key: Vapid
    subject: str
    public_key: str


@lru_cache
def get_vapid() -> VapidConfig | None:
    settings = PushSettings()
    if not settings.vapid_private_key:
        return None
    try:
        if not re.fullmatch(r"mailto:[^@\s]+@[^@\s]+\.[^@\s]+", settings.vapid_subject):
            raise ValueError
        key = Vapid.from_string(settings.vapid_private_key.get_secret_value())
        if not isinstance(key.private_key, ec.EllipticCurvePrivateKey) or not isinstance(
            key.private_key.curve, ec.SECP256R1,
        ):
            raise TypeError
        public_bytes = key.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        return VapidConfig(key, settings.vapid_subject, urlsafe_b64encode(public_bytes).decode().rstrip("="))
    except (TypeError, ValueError, VapidException, AttributeError, UnsupportedAlgorithm):
        logger.warning("Invalid VAPID configuration; mobile push is disabled.")
        return None


class PushHTTPSession(requests.Session):
    def __init__(self) -> None:
        super().__init__()
        self.trust_env = False

    def post(self, url, data=None, json=None, **kwargs):
        return super().post(url, data=data, json=json, allow_redirects=False, **kwargs)


def send_web_push(vapid: VapidConfig, device: PushSubscription, delivery_id: UUID) -> int:
    if not valid_endpoint(device.endpoint):
        return 410
    with PushHTTPSession() as session:
        try:
            response = webpush(
                {"endpoint": device.endpoint, "keys": {"p256dh": device.p256dh, "auth": device.auth}},
                data=json.dumps({"id": str(delivery_id)}),
                vapid_private_key=vapid.key,
                vapid_claims={"sub": vapid.subject},
                ttl=int(push_queries.PUSH_TTL.total_seconds()),
                headers={"Topic": delivery_id.hex, "Urgency": "high"},
                timeout=4,
                requests_session=session,
            )
            return response.status_code
        except WebPushException as error:
            return error.response.status_code if error.response is not None else 0
        except (requests.RequestException, VapidException, ValueError):
            return 0


def process_push(sessions: sessionmaker[Session], idle_seconds: int, send: SendPush) -> bool:
    # Commit the claim before I/O. A crash or ambiguous provider failure must not resend a push.
    with sessions.begin() as db:
        delivery_id = push_queries.claim_delivery(db, datetime.now(UTC))
    if delivery_id is None:
        return False
    with sessions.begin() as db:
        row = push_queries.authorized_delivery(db, delivery_id, datetime.now(UTC), idle_seconds)
        if row is None:
            return True
        _, device = row
        status = send(device, delivery_id)
        if status in {404, 410}:
            db.delete(device)
        elif not 200 <= status < 300:
            logger.warning("Web Push was not accepted by the push service.")
    return True


async def _run(stop: asyncio.Event, vapid: VapidConfig) -> None:
    idle_seconds = AuthSettings().session_idle_timeout_seconds
    next_prune = 0.0

    def send(device: PushSubscription, delivery_id: UUID) -> int:
        return send_web_push(vapid, device, delivery_id)

    def prune(sessions: sessionmaker[Session]) -> None:
        with sessions.begin() as db:
            push_queries.prune(db, datetime.now(UTC), idle_seconds)

    while not stop.is_set():
        try:
            sessions = get_session_factory()
            if monotonic() >= next_prune:
                await asyncio.to_thread(prune, sessions)
                next_prune = monotonic() + 60
            if await asyncio.to_thread(process_push, sessions, idle_seconds, send):
                continue
        except SQLAlchemyError:
            logger.warning("Mobile push storage unavailable; will retry.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except TimeoutError:
            pass


@asynccontextmanager
async def push_lifespan() -> AsyncIterator[None]:
    vapid = get_vapid()
    if vapid is None:
        yield
        return
    stop = asyncio.Event()
    task = asyncio.create_task(_run(stop, vapid))
    try:
        yield
    finally:
        stop.set()
        await task
