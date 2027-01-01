import re
from collections.abc import Generator
from datetime import datetime
from hashlib import sha256
from os import environ
from ssl import create_default_context
from time import monotonic
from typing import Literal, Self
from urllib.parse import quote, unquote
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, Field, StrictBool, ValidationError

from app.whatsapp.client import WhatsAppAPIError
from app.whatsapp.gowa_config import GoWADeviceSettings, PhoneJID
from app.whatsapp.media import MediaFile, mime_base
from app.whatsapp.schemas import ResolvedMedia


class GoWAConnectionError(Exception):
    pass


class GoWAStatus(BaseModel):
    device_id: str
    jid: str = ""
    is_connected: StrictBool
    is_logged_in: StrictBool


class GoWAPairingImage(BaseModel):
    device_id: str
    qr_link: str = Field(max_length=2048)
    qr_duration: int = Field(strict=True, gt=0, le=60)


class GoWAAcknowledgment(BaseModel):
    pass


class GoWAHistoryMessage(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    chat_jid: str = Field(max_length=255)
    sender_jid: str | None = None
    sender_display_name: str | None = None
    content: str | None = None
    timestamp: AwareDatetime
    is_from_me: bool
    media_type: str | None = None


class HistoryPage(BaseModel):
    data: list[GoWAHistoryMessage] = Field(max_length=100)
    pagination: dict[str, int | bool | None]


class GoWASendResult(BaseModel):
    message_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")


class GoWAFile(BaseModel):
    message_id: str
    media_type: str
    file_url: str
    file_size: int = Field(gt=0)
    mime_type: str | None = None


def provider_message_id(account_id: UUID, contact_identity: str, raw_id: str) -> str:
    return "gowa:" + sha256(f"{account_id}:{contact_identity}:{raw_id}".encode()).hexdigest()


def send_message_id(jid: PhoneJID, message_id: UUID) -> str:
    # GoWA v10 generates this before the send. Store it before dispatch to
    # correlate early receipts or history if the HTTP response is lost.
    return (
        "3EB0" + sha256(f"gowa-idempotency\0{jid}\0{message_id}".encode()).hexdigest()[:18].upper()
    )


class GoWAClient:
    def __init__(
        self,
        base_url: str,
        slot: str,
        device: GoWADeviceSettings,
        *,
        jid: str | None = None,
        recipient: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.slot = slot
        self.jid = jid
        self.recipient = recipient
        self.origin = httpx.URL(base_url)
        ca_file = environ.get("BI3LI_GOWA_CA_FILE")
        self.http = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {device.api_key.get_secret_value()}"},
            timeout=httpx.Timeout(12, connect=3),
            follow_redirects=False,
            trust_env=False,
            verify=create_default_context(cafile=ca_file) if ca_file else True,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _request[T: BaseModel](
        self, method: Literal["GET", "POST"], path: str, schema: type[T], **kwargs
    ) -> T:
        operation = "GoWA request"
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.TimeoutException:
            raise WhatsAppAPIError(operation, "timeout") from None
        except httpx.RequestError:
            raise WhatsAppAPIError(operation, "network") from None
        if not response.is_success:
            # An HTTP failure can hide a WhatsApp acceptance.
            raise WhatsAppAPIError(operation, "api", status_code=response.status_code)
        try:
            payload = response.json()
            if payload["code"] != "SUCCESS":
                raise ValueError
            if schema is GoWAAcknowledgment:
                return schema()
            return schema.model_validate(payload["results"])
        except (ValueError, KeyError, TypeError, ValidationError, AttributeError):
            raise WhatsAppAPIError(operation, "response") from None

    def status(self) -> GoWAStatus:
        # This DB-backed, device-key-scoped endpoint fails during the observed
        # PostgreSQL outage even when GoWA /health answers 200.
        status = self._request("GET", f"/devices/{self.slot}/status", GoWAStatus)
        if status.device_id != self.slot:
            raise GoWAConnectionError
        return status

    def connected_status(self) -> GoWAStatus:
        status = self.status()
        if (
            not status.is_connected
            or not status.is_logged_in
            or not status.jid
            or (self.jid is not None and status.jid != self.jid)
        ):
            raise GoWAConnectionError
        return status

    def reconnect(self) -> None:
        self._request("POST", f"/devices/{self.slot}/reconnect", GoWAAcknowledgment)

    def disconnect(self) -> None:
        self._request("POST", f"/devices/{self.slot}/logout", GoWAAcknowledgment)

    def pairing_image(self) -> tuple[bytes, int]:
        result = self._request("GET", f"/devices/{self.slot}/login", GoWAPairingImage)
        try:
            url = httpx.URL(result.qr_link)
        except httpx.InvalidURL:
            raise GoWAConnectionError from None
        if (
            result.device_id != self.slot
            or url.userinfo
            or url.fragment
            or (url.scheme, url.host, url.port)
            != (self.origin.scheme, self.origin.host, self.origin.port)
            or not re.fullmatch(r"/statics/qrcode/scan-qr-[0-9A-Fa-f-]{36}\.png", url.path)
        ):
            raise GoWAConnectionError

        image = bytearray()
        deadline = monotonic() + 8
        try:
            with self.http.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if (
                    not response.is_success
                    or mime_base(response.headers.get("content-type")) != "image/png"
                    or response.headers.get("content-encoding", "identity").lower() != "identity"
                ):
                    raise GoWAConnectionError
                for chunk in response.iter_bytes(chunk_size=4096):
                    if monotonic() > deadline or len(image) + len(chunk) > 128 * 1024:
                        raise GoWAConnectionError
                    image.extend(chunk)
        except httpx.RequestError:
            raise GoWAConnectionError from None
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise GoWAConnectionError
        return bytes(image), result.qr_duration

    def _send(self, endpoint: str, message_id: UUID, **kwargs) -> str:
        if self.jid is None or self.recipient is None:
            raise WhatsAppAPIError("GoWA send", "disabled", status_code=403, code=403)
        try:
            self.connected_status()
        except GoWAConnectionError:
            raise WhatsAppAPIError("GoWA send", "disabled", status_code=409, code=409) from None
        result = self._request(
            "POST",
            f"/send/{endpoint}",
            GoWASendResult,
            headers={"Idempotency-Key": str(message_id)},
            timeout=httpx.Timeout(45, connect=3),
            **kwargs,
        )
        if result.message_id != send_message_id(self.jid, message_id):
            raise WhatsAppAPIError("GoWA send", "response")
        return result.message_id

    def send_text(self, content: str, *, message_id: UUID) -> str:
        return self._send("message", message_id, json={"phone": self.recipient, "message": content})

    def upload_media(self, media: MediaFile) -> None:
        # GoWA has one multipart dispatch request, rather than Meta's upload
        # followed by a send referencing the uploaded ID.
        return None

    def send_media(
        self, media: MediaFile, media_id: str | None, *, caption: str | None, message_id: UUID
    ) -> str:
        endpoint = "file" if media.type == "document" else media.type
        fields = {"phone": self.recipient}
        if caption is not None:
            fields["caption"] = caption
        if media.voice:
            fields["ptt"] = "true"
        with media.path.open("rb") as source:
            return self._send(
                endpoint,
                message_id,
                data=fields,
                files={endpoint: (media.filename, source, media.mime)},
            )

    def history(
        self, chat: str, since: datetime, until: datetime
    ) -> tuple[list[GoWAHistoryMessage], bool]:
        self.connected_status()
        items: list[GoWAHistoryMessage] = []
        for offset in range(0, 500, 100):
            page = self._request(
                "GET",
                f"/chat/{quote(chat, safe='')}/messages",
                HistoryPage,
                params={
                    "start_time": since.isoformat(),
                    "end_time": until.isoformat(),
                    "limit": 100,
                    "offset": offset,
                },
            )
            items.extend(page.data)
            total = page.pagination.get("total")
            if len(page.data) < 100 or (type(total) is int and len(items) >= total):
                return items, False
        return items, True

    def media_location(
        self,
        raw_id: str,
        chat: str,
        *,
        media_type: str,
        mime: str,
        size: int,
        digest: str,
    ) -> ResolvedMedia:
        self.connected_status()
        result = self._request(
            "GET",
            f"/message/{quote(raw_id, safe='')}/download",
            GoWAFile,
            params={"phone": chat},
        )
        response_mime = mime_base(result.mime_type)
        if (
            result.message_id != raw_id
            or result.media_type != media_type
            or result.file_size != size
            or response_mime not in ("", "application/octet-stream", mime)
        ):
            raise WhatsAppAPIError("Resolve GoWA media", "response")
        return ResolvedMedia(
            url=self._media_url(result.file_url), mime_type=mime, file_size=size, sha256=digest
        )

    def _media_url(self, value: str) -> str:
        try:
            url = httpx.URL(value)
            path = unquote(url.path)
            valid = (
                not url.userinfo
                and not url.fragment
                and (url.scheme, url.host, url.port)
                == (self.origin.scheme, self.origin.host, self.origin.port)
                and path.startswith("/statics/media/")
                and "\\" not in path
                and "\0" not in path
                and all(part not in ("", ".", "..") for part in path.split("/")[1:])
                and url.params.get_list("device_id") == [self.slot]
                and len(url.params.get_list("sig")) == 1
                and bool(url.params["sig"])
            )
        except (httpx.InvalidURL, ValueError):
            valid = False
        if not valid:
            raise WhatsAppAPIError("Resolve GoWA media", "response")
        return str(url)

    def iter_media_bytes(self, location: ResolvedMedia) -> Generator[bytes, None, None]:
        deadline = monotonic() + 60
        try:
            with self.http.stream(
                "GET", self._media_url(location.url), headers={"Accept-Encoding": "identity"}
            ) as response:
                if (
                    not response.is_success
                    or response.headers.get("content-encoding", "identity").lower() != "identity"
                    or mime_base(response.headers.get("content-type"))
                    not in ("application/octet-stream", location.mime_type)
                ):
                    raise WhatsAppAPIError("Download GoWA media", "response")
                for chunk in response.iter_raw():
                    if monotonic() > deadline:
                        raise WhatsAppAPIError("Download GoWA media", "timeout")
                    yield chunk
        except httpx.RequestError:
            raise WhatsAppAPIError("Download GoWA media", "network") from None
