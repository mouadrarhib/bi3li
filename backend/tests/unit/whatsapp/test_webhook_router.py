import hmac
from unittest.mock import Mock, patch

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import WhatsAppWebhookSettings
from app.db.session import get_db
from app.main import app

VERIFY_TOKEN = "test-verification-token"
APP_SECRET = "test-webhook-key"
URL = "/api/v1/whatsapp/webhook"
BODY = b'{ "object":"whatsapp_business_account", "entry":[] }\n'
pytestmark = [pytest.mark.anyio, pytest.mark.parametrize("anyio_backend", ["asyncio"])]


def sign(body: bytes) -> str:
    return "sha256=" + hmac.digest(APP_SECRET.encode(), body, "sha256").hex()


@pytest.fixture
async def webhook_dependencies():
    db = Mock(spec=Session)
    get_session = Mock(return_value=db)
    with (
        patch.dict(app.dependency_overrides, {get_db: lambda: get_session()}),
        patch(
            "app.whatsapp.router.WhatsAppWebhookSettings",
            return_value=WhatsAppWebhookSettings(
                _env_file=None, app_secret=APP_SECRET, verify_token=VERIFY_TOKEN
            ),
        ),
        patch("app.whatsapp.router.process_incoming_batches") as process,
    ):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, get_session, db, process


@pytest.mark.parametrize(
    ("mode", "token", "challenge", "status"),
    [
        ("subscribe", VERIFY_TOKEN, "000123", 200),
        ("subscribe", "wrong", "000123", 403),
        ("other", VERIFY_TOKEN, "000123", 403),
        ("subscribe", VERIFY_TOKEN, "", 400),
        ("subscribe", "", "000123", 403),
    ],
)
async def test_webhook_verification(webhook_dependencies, mode, token, challenge, status):
    client, get_session, _, process = webhook_dependencies

    response = await client.get(
        URL,
        params={"hub.mode": mode, "hub.verify_token": token, "hub.challenge": challenge},
    )

    assert response.status_code == status
    assert VERIFY_TOKEN not in response.text
    if status == 200:
        assert response.text == challenge
        assert response.headers["content-type"].startswith("text/plain")
    get_session.assert_not_called()
    process.assert_not_called()


@pytest.mark.parametrize("signature", [None, "sha1=bad", sign(BODY.strip())])
async def test_bad_signature_does_not_open_a_session(webhook_dependencies, signature):
    client, get_session, _, process = webhook_dependencies
    headers = {"X-Hub-Signature-256": signature} if signature else {}

    response = await client.post(URL, content=BODY, headers=headers)

    assert response.status_code == 403
    get_session.assert_not_called()
    process.assert_not_called()


async def test_valid_signature_covers_exact_body_and_dispatches_batches(webhook_dependencies):
    client, _, db, process = webhook_dependencies
    body = b"""{
      "object": "whatsapp_business_account",
      "entry": [{"id": "123", "changes": [
        {"field": "messages", "value": {"statuses": []}},
        {"field": "messages", "value": {"metadata": {"phone_number_id": "456"},
          "messages": [{"id": "wamid.test", "from": "12025550100", "timestamp": "1700000000",
                        "type": "text", "text": {"body": "private message"}}]}}
      ]}]
    }\n"""

    response = await client.post(URL, content=body, headers={"X-Hub-Signature-256": sign(body)})

    assert response.status_code == 200
    assert response.content == b""
    process.assert_called_once()
    session, batches = process.call_args.args
    assert session is db
    [(waba_id, batch)] = batches
    assert waba_id == "123"
    assert batch.metadata.phone_number_id == "456"
    assert batch.messages[0].id == "wamid.test"


async def test_signed_malformed_body_does_not_echo_input(webhook_dependencies):
    client, get_session, _, process = webhook_dependencies
    body = b'{"object":"whatsapp_business_account","entry":"private message"}'

    response = await client.post(URL, content=body, headers={"X-Hub-Signature-256": sign(body)})

    assert response.status_code == 400
    assert "private message" not in response.text
    get_session.assert_not_called()
    process.assert_not_called()


async def test_database_error_requests_retry_without_echoing_details(webhook_dependencies):
    client, _, _, process = webhook_dependencies
    process.side_effect = SQLAlchemyError("private message")

    response = await client.post(URL, content=BODY, headers={"X-Hub-Signature-256": sign(BODY)})

    assert response.status_code == 503
    assert "private message" not in response.text


async def test_signed_status_only_webhook_dispatches_delivery_events(webhook_dependencies):
    client, _, db, _ = webhook_dependencies
    body = b"""{
      "object": "whatsapp_business_account",
      "entry": [{"id": "123", "changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "456"}, "statuses": [
          {"id": "wamid.test", "status": "failed", "timestamp": "1700000000",
           "recipient_id": "12025550100", "errors": [{"code": 131047, "message": "private"}]}
        ]
      }}]}]
    }"""

    with patch("app.whatsapp.router.process_status_batches") as process:
        response = await client.post(URL, content=body, headers={"X-Hub-Signature-256": sign(body)})

    assert response.status_code == 200
    process.assert_called_once()
    session, [(waba_id, batch)] = process.call_args.args
    assert session is db
    assert (waba_id, batch.metadata.phone_number_id) == ("123", "456")
    assert batch.messages == []
    assert batch.statuses[0].errors[0].model_dump() == {"code": 131047}
