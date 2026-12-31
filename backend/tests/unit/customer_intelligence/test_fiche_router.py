from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.auth.schemas import UserProfile
from app.customer_intelligence.router import get_client_fiche


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (LookupError("private owner details"), 404, "Conversation not found"),
        (ValueError("private receipt contents"), 503, "Client fiche unavailable"),
        (SQLAlchemyError("private database contents"), 503, "Client fiche unavailable"),
    ],
)
def test_fiche_route_uses_authenticated_owner_and_hides_internal_errors(
    monkeypatch, error, status, detail
):
    sessions = Mock(spec=sessionmaker)
    reader = Mock(side_effect=error)
    monkeypatch.setattr("app.customer_intelligence.router.read_fiche", reader)
    user = UserProfile(id=uuid4(), email="fixture@example.org", full_name="Fixture")
    conversation_id = uuid4()

    with pytest.raises(HTTPException) as raised:
        get_client_fiche(conversation_id, Response(), user, sessions)

    reader.assert_called_once_with(sessions, user_id=user.id, conversation_id=conversation_id)
    assert raised.value.status_code == status
    assert raised.value.detail == detail
    assert raised.value.headers == {"Cache-Control": "no-store"}
