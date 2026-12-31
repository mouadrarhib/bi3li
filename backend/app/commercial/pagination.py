import base64
import binascii
import re
from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.commercial.schemas import ActionFilters, CommercialAction, Priority
from app.conversations.pagination import InvalidCursor, cursor_scope

_ORDER = {priority: index for index, priority in enumerate(Priority)}


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: str
    priority: Priority
    timestamp: AwareDatetime
    id: str = Field(min_length=1, max_length=150)

    def key(self) -> tuple[int, datetime, str]:
        return _ORDER[self.priority], self.timestamp, self.id


def queue_scope(user_id: UUID, filters: ActionFilters) -> str:
    # A reporting period does not select queue rows and is not part of cursor scope.
    return cursor_scope(
        "commercial/actions/v1", user_id, filters.account_id, filters.label_id,
        filters.model_id, filters.sales_stage, *([filters.action_type] if filters.action_type else []),
    )


def encode_position(action: CommercialAction, scope: str) -> str:
    position = Position(
        scope=scope, priority=action.priority, timestamp=action.due_at or action.created_at,
        id=action.id,
    )
    return base64.urlsafe_b64encode(position.model_dump_json().encode()).decode().rstrip("=")


def decode_position(token: str, scope: str) -> Position:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
        raise InvalidCursor
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        position = Position.model_validate_json(raw)
    except (binascii.Error, ValidationError):
        raise InvalidCursor from None
    if position.scope != scope:
        raise InvalidCursor
    return position
