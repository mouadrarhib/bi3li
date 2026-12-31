from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.commercial.pagination import decode_position, encode_position, queue_scope
from app.commercial.schemas import (
    AccountIdentity,
    ActionFilters,
    ActionNavigation,
    CommercialAction,
    CustomerIdentity,
    Priority,
)
from app.commercial.service import callback_access, next_midnight
from app.conversations.pagination import InvalidCursor


@pytest.mark.parametrize(
    ("now", "midnight"),
    [
        ("2026-03-20T21:00Z", "2026-03-21T00:00Z"),
        ("2026-04-01T22:30Z", "2026-04-01T23:00Z"),
        ("2026-04-01T23:30Z", "2026-04-02T23:00Z"),
    ],
)
def test_queue_boundary_follows_casablanca_midnight(now, midnight):
    assert next_midnight(datetime.fromisoformat(now)) == datetime.fromisoformat(midnight)


@pytest.mark.parametrize(
    ("permission", "status", "blocked", "reason"),
    [
        (True, "allowed", False, None),
        (False, "refused", True, "permission_refused"),
        (None, "unknown", True, "permission_missing"),
    ],
)
def test_callback_permission_is_fail_closed(permission, status, blocked, reason):
    access = callback_access(permission)

    assert (access.status, access.blocked, access.reason) == (status, blocked, reason)


def test_cursor_is_bound_to_owner_and_queue_filters_but_not_reporting_period():
    user_id, account_id, conversation_id = uuid4(), uuid4(), uuid4()
    filters = ActionFilters(account_id=account_id)
    scope = queue_scope(user_id, filters)
    action = CommercialAction(
        id=f"{conversation_id}:sales:{uuid4()}",
        customer=CustomerIdentity(id=uuid4(), phone_number="0", profile_name=None),
        account=AccountIdentity(id=account_id, phone_number="1", display_name=None),
        conversation_id=conversation_id,
        action_type="follow_up", status="pending", priority=Priority.UNDATED,
        created_at=datetime(2026, 4, 1, tzinfo=UTC),
        navigation=ActionNavigation(
            path=f"/conversations/{conversation_id}", control="fiche_sales_record",
            record_id=str(uuid4()), revision=1,
        ),
    )

    token = encode_position(action, scope)

    assert decode_position(token, scope).id == action.id
    assert queue_scope(user_id, filters.model_copy(update={"period": "yesterday"})) == scope
    for different in (queue_scope(uuid4(), filters), queue_scope(user_id, ActionFilters())):
        with pytest.raises(InvalidCursor):
            decode_position(token, different)
    with pytest.raises(InvalidCursor):
        decode_position("not+a+cursor", scope)
