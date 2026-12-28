from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.orm import Session

from app.contacts.queries import get_contact_by_whatsapp_id


def test_get_contact_by_whatsapp_id_filters_by_owner_when_contact_missing() -> None:
    user_id = uuid4()
    db = Mock(spec=Session)
    db.scalar.return_value = None

    result = get_contact_by_whatsapp_id(db, user_id=user_id, whatsapp_id="contact-123")

    assert result is None
    db.scalar.assert_called_once()
    statement = db.scalar.call_args.args[0]
    assert "WHERE contacts.user_id = :user_id_1 AND contacts.whatsapp_id = :whatsapp_id_1" in str(
        statement
    )
    assert statement.compile().params == {"user_id_1": user_id, "whatsapp_id_1": "contact-123"}
