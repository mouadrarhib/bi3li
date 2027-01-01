import json
from base64 import urlsafe_b64encode
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid

from app.notifications.push_models import PushSubscription
from app.notifications.push_schemas import valid_endpoint
from app.notifications.push_service import VapidConfig, process_push, send_web_push


@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/Ab-123:token",
    "https://updates.push.services.mozilla.com/wpush/v2/Ab-123",
    "https://web.push.apple.com/Ab-123",
])
def test_supported_endpoint(endpoint):
    assert valid_endpoint(endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/token",
    "https://fcm.googleapis.com.evil.test/fcm/send/token",
    "https://fcm.googleapis.com@127.0.0.1/fcm/send/token",
    "https://fcm.googleapis.com/fcm/send/../token",
    "https://fcm.googleapis.com/fcm/send/token?redirect=1",
    "https://fcm.googleapis.com:443/fcm/send/token",
])
def test_unsupported_endpoint(endpoint):
    assert not valid_endpoint(endpoint)


def test_web_push_uses_only_opaque_delivery_id():
    vapid = Vapid(ec.generate_private_key(ec.SECP256R1()))
    device = PushSubscription(
        endpoint="https://web.push.apple.com/token", p256dh="public", auth="auth",
    )
    delivery = uuid4()
    with patch("app.notifications.push_service.webpush", return_value=Mock(status_code=201)) as push:
        assert send_web_push(VapidConfig(vapid, "mailto:push@example.test", ""), device, delivery) == 201

    arguments = push.call_args.kwargs
    assert json.loads(arguments["data"]) == {"id": str(delivery)}
    assert arguments["headers"]["Topic"] == delivery.hex
    assert arguments["vapid_private_key"] is vapid


def test_vapid_and_encryption_with_simulated_transport_and_no_redirects():
    key = ec.generate_private_key(ec.SECP256R1())
    client_key = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    )
    device = PushSubscription(
        endpoint="https://fcm.googleapis.com/fcm/send/token",
        p256dh=urlsafe_b64encode(client_key).decode().rstrip("="),
        auth=urlsafe_b64encode(bytes(16)).decode().rstrip("="),
    )
    options = VapidConfig(Vapid(key), "mailto:push@example.test", "")
    response = requests.Response()
    response.status_code = 307
    response._content = b""
    response.headers["Location"] = "https://example.test/"
    delivery_id = uuid4()
    with patch.object(requests.Session, "request", return_value=response) as transport:
        assert send_web_push(options, device, delivery_id) == 307

    transport.assert_called_once()
    arguments = transport.call_args.kwargs
    assert arguments["allow_redirects"] is False
    assert arguments["headers"]["content-encoding"] == "aes128gcm"
    assert arguments["headers"]["Authorization"].startswith("vapid ")
    assert str(delivery_id).encode() not in arguments["data"]


@pytest.mark.parametrize("status,expired", [(201, False), (0, False), (404, True), (410, True)])
def test_simulated_delivery_claims_once_and_removes_gone_endpoints(status, expired):
    db = Mock()
    sessions = MagicMock()
    sessions.begin.return_value.__enter__.return_value = db
    delivery_id, device = uuid4(), Mock()
    send = Mock(return_value=status)
    with (
        patch("app.notifications.push_queries.claim_delivery", side_effect=[delivery_id, None]),
        patch("app.notifications.push_queries.authorized_delivery", return_value=(Mock(), device)),
    ):
        assert process_push(sessions, 1800, send)
        assert not process_push(sessions, 1800, send)
    send.assert_called_once_with(device, delivery_id)
    if expired:
        db.delete.assert_called_once_with(device)
    else:
        db.delete.assert_not_called()
