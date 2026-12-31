from collections.abc import Generator, Iterator
from time import monotonic
from typing import Literal, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import WhatsAppSettings
from app.whatsapp.media import MediaFile, valid_media_id
from app.whatsapp.schemas import (
    BusinessAccount,
    MediaLocation,
    PhoneNumber,
    PhoneNumberPage,
    ResolvedMedia,
    SendTextResult,
    UploadedMedia,
)

ErrorKind = Literal["api", "token", "permission", "network", "timeout", "response", "disabled"]


class WhatsAppAPIError(Exception):
    def __init__(
        self,
        operation: str,
        kind: ErrorKind,
        *,
        status_code: int | None = None,
        code: int | None = None,
        subcode: int | None = None,
    ) -> None:
        self.operation = operation
        self.kind = kind
        self.status_code = status_code
        self.code = code
        self.subcode = subcode
        reasons = {
            "api": "Meta rejected the request",
            "token": "Meta rejected the access token; check META_ACCESS_TOKEN",
            "permission": "the token lacks permission or access to this Meta asset",
            "network": "could not reach Meta",
            "timeout": "the request to Meta timed out",
            "response": "Meta returned an unexpected response",
            "disabled": "WhatsApp sending is disabled",
        }
        details = []
        if status_code is not None:
            details.append(f"HTTP {status_code}")
        if code is not None:
            details.append(f"Meta code {code}")
        if subcode is not None:
            details.append(f"subcode {subcode}")
        suffix = f" ({', '.join(details)})" if details else ""
        super().__init__(f"{operation}: {reasons[kind]}{suffix}.")


class WhatsAppCloudClient:
    def __init__(
        self, settings: WhatsAppSettings, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._waba_id = settings.waba_id
        self._phone_number_id = settings.phone_number_id
        self._authorized_recipient = settings.authorized_recipient
        self._outbound_enabled = settings.outbound_enabled
        self._http = httpx.Client(
            base_url=f"https://graph.facebook.com/{settings.api_version}/",
            headers={"Authorization": f"Bearer {settings.access_token.get_secret_value()}"},
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=False,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def get_business_account(self) -> BusinessAccount:
        return self._get(self._waba_id, {"fields": "id"}, BusinessAccount, "Read META_WABA_ID")

    def list_phone_numbers(self) -> Iterator[PhoneNumber]:
        operation = "List phone numbers for META_WABA_ID"
        params = {"fields": "id,display_phone_number"}
        seen_cursors: set[str] = set()
        while True:
            page = self._get(f"{self._waba_id}/phone_numbers", params, PhoneNumberPage, operation)
            yield from page.data
            if page.paging is None or not page.paging.next:
                return

            # Use the cursor on the original endpoint, never follow a URL from Meta.
            cursor = page.paging.cursors.after if page.paging.cursors else None
            if not cursor or cursor in seen_cursors:
                raise WhatsAppAPIError(operation, "response")
            seen_cursors.add(cursor)
            params["after"] = cursor

    def _get[ResponseModel: BaseModel](
        self,
        path: str,
        params: dict[str, str],
        schema: type[ResponseModel],
        operation: str,
    ) -> ResponseModel:
        return self._request("GET", path, schema, operation, params=params)

    def send_text(self, content: str, *, message_id: UUID) -> str:
        return self._send_message(
            "text", {"body": content, "preview_url": False}, message_id=message_id
        )

    def upload_media(self, media: MediaFile) -> str:
        # Meta requires the codec parameter for Ogg uploads; local storage uses the base MIME type.
        mime = "audio/ogg; codecs=opus" if media.mime == "audio/ogg" else media.mime
        with media.path.open("rb") as file:
            result = self._request(
                "POST",
                f"{self._phone_number_id}/media",
                UploadedMedia,
                "Upload WhatsApp media",
                data={"messaging_product": "whatsapp", "type": mime},
                files={"file": (media.filename, file, mime)},
            )
        return result.id

    def send_media(
        self, media: MediaFile, media_id: str | None, *, caption: str | None, message_id: UUID
    ) -> str:
        payload: dict[str, object] = {"id": media_id}
        if media.type == "document":
            payload["filename"] = media.filename
        if caption is not None:
            payload["caption"] = caption
        if media.voice:
            payload["voice"] = True
        return self._send_message(media.type, payload, message_id=message_id)

    def media_location(self, media_id: str) -> MediaLocation:
        if not valid_media_id(media_id):
            raise WhatsAppAPIError("Resolve WhatsApp media", "response")
        result = self._get(
            media_id,
            {"phone_number_id": self._phone_number_id},
            MediaLocation,
            "Resolve WhatsApp media",
        )
        if result.id != media_id:
            raise WhatsAppAPIError("Resolve WhatsApp media", "response")
        return result

    def iter_media_bytes(self, location: ResolvedMedia) -> Generator[bytes, None, None]:
        operation = "Download WhatsApp media"
        try:
            url = httpx.URL(location.url)
        except (httpx.InvalidURL, ValueError):
            raise WhatsAppAPIError(operation, "response") from None
        if (
            url.scheme != "https"
            or url.host not in {"lookaside.fbsbx.com", "lookaside.facebook.com"}
            or url.port not in (None, 443)
            or url.userinfo
        ):
            raise WhatsAppAPIError(operation, "response")
        deadline = monotonic() + 90
        try:
            with self._http.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if not response.is_success:
                    raise self._api_error(operation, response.status_code, None)
                # Check the overall deadline on each transport chunk. Buffering
                # fixed-size chunks here can hide a slow trickle from the timer.
                for chunk in response.iter_bytes():
                    if monotonic() > deadline:
                        raise WhatsAppAPIError(operation, "timeout")
                    yield chunk
        except httpx.TimeoutException:
            raise WhatsAppAPIError(operation, "timeout") from None
        except httpx.RequestError:
            raise WhatsAppAPIError(operation, "network") from None

    def _send_message(self, kind: str, payload: dict[str, object], *, message_id: UUID) -> str:
        result = self._request(
            "POST",
            f"{self._phone_number_id}/messages",
            SendTextResult,
            f"Send WhatsApp {kind}",
            body={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": self._authorized_recipient,
                "type": kind,
                kind: payload,
                "biz_opaque_callback_data": str(message_id),
            },
        )
        return result.messages[0].id

    def _request[ResponseModel: BaseModel](
        self,
        method: Literal["GET", "POST"],
        path: str,
        schema: type[ResponseModel],
        operation: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, object] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, object, str]] | None = None,
    ) -> ResponseModel:
        if method == "POST" and not self._outbound_enabled:
            raise WhatsAppAPIError(operation, "disabled")
        try:
            response = self._http.request(
                method, path, params=params, json=body, data=data, files=files
            )
        except httpx.TimeoutException:
            raise WhatsAppAPIError(operation, "timeout") from None
        except httpx.RequestError:
            raise WhatsAppAPIError(operation, "network") from None

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if not response.is_success or (isinstance(payload, dict) and "error" in payload):
            raise self._api_error(operation, response.status_code, payload)

        try:
            return schema.model_validate(payload)
        except ValidationError:
            raise WhatsAppAPIError(
                operation, "response", status_code=response.status_code
            ) from None

    @staticmethod
    def _api_error(operation: str, status_code: int, payload: object) -> WhatsAppAPIError:
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        subcode = error.get("error_subcode") if isinstance(error, dict) else None
        code = code if type(code) is int else None
        subcode = subcode if type(subcode) is int else None
        kind: ErrorKind = "api"
        if status_code == 401 or code in (102, 190):
            kind = "token"
        elif status_code == 403 or code in (10, 200):
            kind = "permission"
        # Meta's free-text errors can echo sensitive request data.
        return WhatsAppAPIError(
            operation, kind, status_code=status_code, code=code, subcode=subcode
        )
