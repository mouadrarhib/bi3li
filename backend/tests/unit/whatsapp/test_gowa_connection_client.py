import httpx
import pytest

from app.whatsapp.gowa_client import GoWAClient, GoWAConnectionError
from app.whatsapp.gowa_config import GoWADeviceSettings

ORIGIN = "https://gowa.test"
QR_PATH = "/statics/qrcode/scan-qr-184b7cee-d154-47ba-b664-bbb36947baa7.png"
PNG = b"\x89PNG\r\n\x1a\nfixture"


@pytest.mark.parametrize(
    ("url", "slot"),
    [
        (f"https://other.test{QR_PATH}", "test-slot"),
        (f"https://gowa.test:8181{QR_PATH}", "test-slot"),
        (f"https://user@gowa.test{QR_PATH}", "test-slot"),
        (f"{ORIGIN}/statics/media/file.png", "test-slot"),
        (f"{ORIGIN}{QR_PATH}", "other-slot"),
    ],
)
def test_pairing_refuses_untrusted_image_location_without_fetching(url, slot):
    def response(request):
        assert request.url.path == "/devices/test-slot/login"
        return httpx.Response(
            200,
            json={
                "code": "SUCCESS",
                "results": {"device_id": slot, "qr_link": url, "qr_duration": 30},
            },
        )

    device = GoWADeviceSettings(api_key="a" * 32, webhook_secret="b" * 32)
    with (
        GoWAClient(ORIGIN, "test-slot", device, transport=httpx.MockTransport(response)) as client,
        pytest.raises(GoWAConnectionError),
    ):
        client.pairing_image()


@pytest.mark.parametrize(
    "asset",
    [
        httpx.Response(302, headers={"Location": "https://other.test/"}),
        httpx.Response(200, headers={"Content-Type": "image/png"}, content=PNG * 10_000),
        httpx.Response(200, headers={"Content-Type": "text/html"}, content=PNG),
        httpx.Response(200, headers={"Content-Type": "image/png"}, content=b"not a png"),
    ],
)
def test_pairing_refuses_redirects_and_invalid_images(asset):
    def response(request):
        if request.url.path == "/devices/test-slot/login":
            return httpx.Response(
                200,
                json={
                    "code": "SUCCESS",
                    "results": {
                        "device_id": "test-slot",
                        "qr_link": ORIGIN + QR_PATH,
                        "qr_duration": 30,
                    },
                },
            )
        assert request.url.path == QR_PATH and request.url.host == "gowa.test"
        return asset

    device = GoWADeviceSettings(api_key="a" * 32, webhook_secret="b" * 32)
    with (
        GoWAClient(ORIGIN, "test-slot", device, transport=httpx.MockTransport(response)) as client,
        pytest.raises(GoWAConnectionError),
    ):
        client.pairing_image()
