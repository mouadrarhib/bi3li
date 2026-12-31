import json
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.core.config import WhatsAppSettings
from app.whatsapp.client import WhatsAppAPIError, WhatsAppCloudClient


def test_send_text_posts_to_configured_phone_id_and_recipient() -> None:
    settings = WhatsAppSettings(
        _env_file=None,
        waba_id="123",
        phone_number_id="456",
        api_version="v99.0",
        authorized_recipient="+1 202-555-0100",
        display_number="12025550101",
        access_token="test-token",
        app_secret="test-secret",
        verify_token="test-verify",
    )
    message_id = uuid4()
    handler = Mock(return_value=httpx.Response(200, json={"messages": [{"id": "wamid.sent"}]}))
    with WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client:
        result = client.send_text("test payload", message_id=message_id)

    request = handler.call_args.args[0]
    assert result == "wamid.sent"
    assert request.method == "POST"
    assert str(request.url) == "https://graph.facebook.com/v99.0/456/messages"
    assert request.headers["Authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "12025550100",
        "type": "text",
        "text": {"body": "test payload", "preview_url": False},
        "biz_opaque_callback_data": str(message_id),
    }


def test_disabled_outbound_blocks_provider_posts_but_allows_reads(monkeypatch) -> None:
    monkeypatch.setenv("META_OUTBOUND_ENABLED", "false")
    settings = WhatsAppSettings(
        _env_file=None,
        waba_id="123",
        phone_number_id="456",
        api_version="v99.0",
        authorized_recipient="12025550100",
        display_number="12025550101",
        access_token="test-token",
        app_secret="test-secret",
        verify_token="test-verify",
    )
    handler = Mock(return_value=httpx.Response(200, json={"id": "123"}))

    with WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(WhatsAppAPIError) as rejected:
            client.send_text("test payload", message_id=uuid4())
        assert rejected.value.kind == "disabled"
        handler.assert_not_called()
        assert client.get_business_account().id == "123"

    assert handler.call_args.args[0].method == "GET"
