import json
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.auth.models import UserSession
from app.auth.security import generate_session_token, hash_session_token
from app.commercial.refresh import refresh_batch
from app.notifications.push_models import PushDelivery, PushSubscription
from app.notifications.push_queries import prune
from app.notifications.push_service import process_push
from app.notifications.service import process_reminders
from tests.integration.test_commercial_actions import api, label_api, publish, sales, task
from tests.integration.test_conversation_assistance import account_threads
from tests.integration.test_customer_labels import ORIGIN
from tests.integration.test_gowa_provider import CUSTOMER, PREFIX, gowa, lab, now, signed
from tests.unit.customer_intelligence.wire import event

__all__ = ["api", "lab", "label_api"]
ROOT = "/api/v1/notifications/push"


@pytest.fixture
def sessions(postgres_at):
    # Push and reminder workers claim jobs across all owners in the database.
    with postgres_at() as (engine, _):
        yield sessionmaker(bind=engine)


def device_data(session_id, *, expires=None):
    key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    )
    return {
        "session_id": str(session_id), "endpoint": f"https://web.push.apple.com/{uuid4().hex}",
        "p256dh": urlsafe_b64encode(key).decode().rstrip("="),
        "auth": urlsafe_b64encode(bytes(16)).decode().rstrip("="), "expiration_time": expires,
    }


def another_session(sessions, owner):
    token = generate_session_token()
    with sessions.begin() as db:
        session = UserSession(
            user_id=owner, token_hash=hash_session_token(token),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(session)
        db.flush()
        return session.id, {"Origin": ORIGIN, "Cookie": f"bi3li_session={token}"}


@pytest.fixture
def push_key():
    with patch("app.notifications.push_router.get_vapid", return_value=Mock(public_key="public")):
        yield


def test_preferences_commercial_push_navigation_and_isolation(api, push_key):
    client, headers = api.client, api.owner.headers
    status = client.post(f"{ROOT}/status", headers=headers, json={}).raise_for_status().json()
    assert status["enabled"] is False and status["public_key"] == "public"
    sub = device_data(status["session_id"])
    assert client.put(f"{ROOT}/subscription", headers=headers, json=sub).status_code == 204
    assert client.put(f"{ROOT}/subscription", headers=headers, json=sub).status_code == 204
    assert client.put(f"{ROOT}/subscription", headers={**headers, "Origin": "https://wrong.test"},
                      json=sub).status_code == 403
    other_status = client.post(f"{ROOT}/status", headers=api.other.headers, json={
        "endpoint": sub["endpoint"],
    }).raise_for_status().json()
    assert other_status["enabled"] is False
    assert client.put(f"{ROOT}/subscription", headers=api.other.headers, json={
        **sub, "session_id": other_status["session_id"],
    }).status_code == 409
    same_owner_session, second_headers = another_session(api.sessions, api.owner.id)
    for foreign_headers, session_id in (
        (second_headers, same_owner_session), (api.other.headers, other_status["session_id"]),
    ):
        assert client.request("DELETE", f"{ROOT}/subscription", headers=foreign_headers, json={
            "endpoint": sub["endpoint"], "session_id": str(session_id),
        }).status_code == 204

    thread = next(iter(account_threads(api).values()))
    publish(api, thread, "Rappelez-moi.", event("call_requested"))
    due = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    callback = sales(api, thread, task("callback", "scheduled", due_at=due))
    overdue = sales(api, thread, task("quotation", due_at=due))
    refresh_batch(api.sessions, owner=api.owner.id)
    assert process_reminders(api.sessions) == 2
    assert process_reminders(api.sessions) == 0

    send = Mock(return_value=201)
    with ThreadPoolExecutor(max_workers=3) as pool:
        claimed = list(pool.map(lambda _: process_push(api.sessions, 1800, send), range(3)))
    assert claimed == [True] * 3
    assert not process_push(api.sessions, 1800, send)
    assert send.call_count == 3
    targets = {}
    for (_, delivery_id), _ in send.call_args_list:
        payload = {"id": str(delivery_id), "endpoint": sub["endpoint"]}
        response = client.post(f"{ROOT}/target", headers=headers, json=payload)
        assert response.headers["Cache-Control"] == "no-store"
        target = response.raise_for_status().json()
        assert target["conversation_id"] == str(thread)
        targets[target["kind"]] = target["record_id"]
        assert client.post(f"{ROOT}/target", headers=second_headers, json=payload).status_code == 404
        assert client.post(f"{ROOT}/target", headers=api.other.headers, json=payload).status_code == 404
        assert client.post(f"{ROOT}/target", headers=headers, json={
            **payload, "endpoint": device_data(status["session_id"])["endpoint"],
        }).status_code == 404
    assert targets == {"assistance": "1", "callback_due": callback["id"], "overdue_action": overdue["id"]}

    assert client.post("/api/v1/auth/logout", headers=headers, json={"forget_browser": False}).status_code == 204
    assert client.post(f"{ROOT}/target", headers=headers, json=payload).status_code == 401
    with api.sessions() as db:
        assert db.scalar(select(PushSubscription.id).where(PushSubscription.user_id == api.owner.id)) is None


def test_signed_provider_replays_queue_once_per_active_device_and_expiry_cleans_up(lab, sessions):
    client, _, owner, other, *_ = lab
    primary, _ = another_session(sessions, owner)
    second, _ = another_session(sessions, owner)
    foreign, _ = another_session(sessions, other)
    with sessions.begin() as db:
        for user_id, session_id in ((owner, primary), (owner, second), (other, foreign)):
            values = device_data(session_id)
            db.add(PushSubscription(
                user_id=user_id, session_id=session_id,
                endpoint=values["endpoint"], p256dh=values["p256dh"], auth=values["auth"],
            ))
    replay = uuid4()
    timestamp = now()
    for _ in range(2):
        assert gowa(client, delivery=replay, timestamp=timestamp).status_code == 204
    assert gowa(client, timestamp=timestamp).status_code == 204  # same message, different request ID
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{
        "id": "987", "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "876"}, "messages": [{
                "id": f"wamid.push-{uuid4()}", "from": CUSTOMER,
                "timestamp": str(int(now().timestamp())), "type": "text",
                "text": {"body": "Synthetic push test"},
            }],
        }}],
    }]}).encode()
    for _ in range(2):
        assert client.post(f"{PREFIX}/webhook", content=body,
                           headers=signed(body, "e" * 32)).status_code == 200
    with sessions.begin() as db:
        deliveries = db.scalars(select(PushDelivery).where(PushDelivery.user_id == owner)).all()
        assert len(deliveries) == 4
        assert {row.kind for row in deliveries} == {"incoming_message"}
        assert len({row.source_id for row in deliveries}) == 2
        assert len({row.subscription_id for row in deliveries}) == 2
        assert db.scalar(select(PushDelivery.id).where(PushDelivery.user_id == other)) is None
        db.execute(update(UserSession).where(UserSession.id == second).values(
            last_activity_at=datetime.now(UTC) - timedelta(hours=1),
        ))
        prune(db, datetime.now(UTC), 1800)
    expired_service = Mock(return_value=410)
    assert process_push(sessions, 1800, expired_service)
    assert not process_push(sessions, 1800, expired_service)
    expired_service.assert_called_once()
    with sessions() as db:
        assert db.scalar(select(PushSubscription.id).where(PushSubscription.user_id == owner)) is None
        assert db.scalar(select(PushSubscription.id).where(PushSubscription.user_id == other)) is not None
