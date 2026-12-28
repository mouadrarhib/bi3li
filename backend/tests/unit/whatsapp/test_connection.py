import sys
from unittest.mock import Mock, patch

import httpx
import pytest

from app.cli import main
from app.core.config import WhatsAppSettings
from app.whatsapp.client import WhatsAppCloudClient

META_ENV = {
    "META_ACCESS_TOKEN": "test-access-token",
    "META_APP_SECRET": "test-app-secret",
    "META_VERIFY_TOKEN": "test-verify-token",
    "META_WABA_ID": "123",
    "META_PHONE_NUMBER_ID": "456",
    "META_DISPLAY_NUMBER": "+1 (202) 555-0100",
    "META_AUTHORIZED_RECIPIENT": "+1 202 555 0101",
    "META_API_VERSION": "v99.0",
}


@pytest.fixture
def meta_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in META_ENV.items():
        monkeypatch.setenv(name, value)


def run_check(handler: Mock) -> int:
    def make_client(settings: WhatsAppSettings) -> WhatsAppCloudClient:
        return WhatsAppCloudClient(settings, transport=httpx.MockTransport(handler))

    with (
        patch.object(sys, "argv", ["app.cli", "check-whatsapp"]),
        patch(
            "app.cli.WhatsAppSettings",
            side_effect=lambda: WhatsAppSettings(_env_file=None),
        ),
        patch("app.cli.WhatsAppCloudClient", side_effect=make_client),
    ):
        return main()


@pytest.mark.usefixtures("meta_env")
def test_check_whatsapp_verifies_account_and_normalized_phone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = Mock(
        side_effect=[
            httpx.Response(200, json={"id": "123"}),
            httpx.Response(
                200,
                json={
                    "data": [{"id": "789", "display_phone_number": "12025550102"}],
                    "paging": {
                        "next": "https://untrusted.example/next",
                        "cursors": {"after": "next-page"},
                    },
                },
            ),
            httpx.Response(
                200,
                json={"data": [{"id": "456", "display_phone_number": "1 202-555.0100"}]},
            ),
        ]
    )

    assert run_check(handler) == 0

    output = capsys.readouterr()
    assert "WhatsApp connection verified" in output.out
    assert not output.err
    requests = [call.args[0] for call in handler.call_args_list]
    assert [request.url.path for request in requests] == [
        "/v99.0/123",
        "/v99.0/123/phone_numbers",
        "/v99.0/123/phone_numbers",
    ]
    assert [dict(request.url.params) for request in requests] == [
        {"fields": "id"},
        {"fields": "id,display_phone_number"},
        {"fields": "id,display_phone_number", "after": "next-page"},
    ]
    for request in requests:
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert request.url.host == "graph.facebook.com"
        assert request.headers["Authorization"] == "Bearer test-access-token"
        assert request.extensions["timeout"] == {
            "connect": 5.0,
            "read": 10.0,
            "write": 10.0,
            "pool": 10.0,
        }


@pytest.mark.usefixtures("meta_env")
def test_check_whatsapp_reports_invalid_token_without_echoing_meta_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = Mock(
        return_value=httpx.Response(
            400,
            json={
                "error": {
                    "message": "Rejected test-access-token test-app-secret test-verify-token",
                    "code": 190,
                    "error_subcode": 463,
                }
            },
        )
    )

    assert run_check(handler) == 1

    output = capsys.readouterr()
    assert "Meta rejected the access token" in output.err
    assert "HTTP 400, Meta code 190, subcode 463" in output.err
    for name in ("META_ACCESS_TOKEN", "META_APP_SECRET", "META_VERIFY_TOKEN"):
        assert META_ENV[name] not in output.out + output.err
    handler.assert_called_once()


@pytest.mark.usefixtures("meta_env")
@pytest.mark.parametrize(
    ("account_id", "phones", "mismatch"),
    [
        ("789", [], "META_WABA_ID differs"),
        (
            "123",
            [{"id": "789", "display_phone_number": "12025550100"}],
            "META_PHONE_NUMBER_ID was not found",
        ),
        (
            "123",
            [{"id": "456", "display_phone_number": "12025550199"}],
            "META_DISPLAY_NUMBER differs",
        ),
    ],
)
def test_check_whatsapp_reports_identity_mismatches(
    capsys: pytest.CaptureFixture[str],
    account_id: str,
    phones: list[dict[str, str]],
    mismatch: str,
) -> None:
    handler = Mock(
        side_effect=[
            httpx.Response(200, json={"id": account_id}),
            httpx.Response(200, json={"data": phones}),
        ]
    )

    assert run_check(handler) == 1

    assert mismatch in capsys.readouterr().err
    assert handler.call_count == (1 if account_id != "123" else 2)


@pytest.mark.usefixtures("meta_env")
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (httpx.ConnectError("private transport detail"), "could not reach Meta"),
        (httpx.ReadTimeout("private transport detail"), "request to Meta timed out"),
        (httpx.Response(403, text="private upstream detail"), "lacks permission"),
        (
            httpx.Response(200, json={"unknown": "private upstream detail"}),
            "unexpected response",
        ),
    ],
)
def test_check_whatsapp_reports_safe_connection_errors(
    capsys: pytest.CaptureFixture[str],
    failure: Exception | httpx.Response,
    message: str,
) -> None:
    handler = Mock(side_effect=[failure])

    assert run_check(handler) == 1

    output = capsys.readouterr()
    assert message in output.err
    assert "private" not in output.out + output.err


@pytest.mark.usefixtures("meta_env")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("META_ACCESS_TOKEN", ""),
        ("META_ACCESS_TOKEN", "invalid bearer"),
        ("META_APP_SECRET", None),
        ("META_VERIFY_TOKEN", " "),
        ("META_WABA_ID", "123/other"),
        ("META_PHONE_NUMBER_ID", "not-an-id"),
        ("META_DISPLAY_NUMBER", "local number"),
        ("META_AUTHORIZED_RECIPIENT", "not-a-number"),
        ("META_API_VERSION", "https://untrusted.example"),
    ],
)
def test_check_whatsapp_rejects_invalid_settings_before_requests(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    handler = Mock()

    assert run_check(handler) == 1

    output = capsys.readouterr()
    assert "WhatsApp configuration is invalid" in output.err
    assert f"{name}:" in output.err
    if value and value.strip():
        assert value not in output.out + output.err
    handler.assert_not_called()
