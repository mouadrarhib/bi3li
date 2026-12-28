import sys
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.auth.models import User
from app.cli import main
from app.core.config import WhatsAppSettings
from app.whatsapp.service import WhatsAppAssociationError, associate_account


@pytest.fixture
def settings() -> WhatsAppSettings:
    return WhatsAppSettings(
        _env_file=None,
        access_token="test-token",
        app_secret="test-key",
        verify_token="test-verify-token",
        waba_id="123",
        phone_number_id="456",
        display_number="+12025550100",
        authorized_recipient="+12025550101",
        api_version="v99.0",
    )


@pytest.mark.parametrize(
    ("confirmation", "verified", "status"),
    [
        ("yes", True, 0),
        ("no", True, 1),
        ("yes", False, 1),
    ],
)
def test_association_cli_requires_verified_identity_and_explicit_confirmation(
    settings, confirmation, verified, status
):
    with (
        patch.object(
            sys,
            "argv",
            [
                "app.cli",
                "associate-whatsapp",
                "--email",
                "User@EXAMPLE.COM",
            ],
        ),
        patch("app.cli.load_whatsapp_settings", return_value=settings),
        patch("app.cli.verify_whatsapp_connection", return_value=verified) as verify,
        patch("builtins.input", return_value=confirmation) as prompt,
        patch("app.cli.get_session_factory") as factory,
        patch("app.cli.associate_account") as associate,
    ):
        result = main()

    assert result == status
    verify.assert_called_once_with(settings)
    assert prompt.call_count == int(verified)
    if status == 0:
        associate.assert_called_once_with(
            factory.return_value.return_value.__enter__.return_value,
            settings,
            "user@example.com",
        )
    else:
        factory.assert_not_called()
        associate.assert_not_called()


@pytest.mark.parametrize("same_association", [True, False])
def test_existing_phone_association_is_never_reassigned(settings, same_association):
    db = MagicMock(spec=Session)
    user = User(id=uuid4(), is_active=True)
    with (
        patch("app.whatsapp.service.get_user_by_email", return_value=user),
        patch("app.whatsapp.service.insert_whatsapp_account", return_value=False) as insert,
        patch(
            "app.whatsapp.service.has_whatsapp_association", return_value=same_association
        ) as existing,
    ):
        if same_association:
            associate_account(db, settings, "user@example.com")
        else:
            with pytest.raises(WhatsAppAssociationError, match="conflicting"):
                associate_account(db, settings, "user@example.com")

    insert.assert_called_once_with(
        db,
        user_id=user.id,
        waba_id=settings.waba_id,
        phone_number_id=settings.phone_number_id,
        phone_number=settings.display_number,
    )
    assert existing.call_args == insert.call_args
