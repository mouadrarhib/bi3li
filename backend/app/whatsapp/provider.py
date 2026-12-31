from collections.abc import Generator
from typing import Protocol
from uuid import UUID

from app.whatsapp.media import MediaFile
from app.whatsapp.schemas import ResolvedMedia


class MessagingProvider(Protocol):
    def send_text(self, content: str, *, message_id: UUID) -> str: ...

    def upload_media(self, media: MediaFile) -> str | None: ...

    def send_media(
        self, media: MediaFile, media_id: str | None, *, caption: str | None, message_id: UUID
    ) -> str: ...


class MediaProvider(Protocol):
    def iter_media_bytes(self, location: ResolvedMedia) -> Generator[bytes, None, None]: ...
