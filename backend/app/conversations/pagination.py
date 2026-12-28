import base64
import binascii
import json
import re
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError


class InvalidCursor(Exception):
    pass


class CursorPosition(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    scope: str
    timestamp: AwareDatetime | None
    id: UUID


def cursor_scope(*parts: str | UUID | bool | None) -> str:
    # Bind the paging position to these filters without including contact search text.
    return sha256(json.dumps(parts, default=str).encode()).hexdigest()


def encode_cursor(scope: str, timestamp: datetime | None, row_id: UUID) -> str:
    position = CursorPosition(scope=scope, timestamp=timestamp, id=row_id)
    return base64.urlsafe_b64encode(position.model_dump_json().encode()).decode().rstrip("=")


def decode_cursor(token: str, scope: str) -> CursorPosition:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
        raise InvalidCursor
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        position = CursorPosition.model_validate_json(raw)
    except (binascii.Error, ValidationError):
        raise InvalidCursor from None
    if position.scope != scope:
        raise InvalidCursor
    return position
