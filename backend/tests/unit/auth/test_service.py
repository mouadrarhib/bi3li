from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from app.auth.schemas import AdminCredentials
from app.auth.service import DuplicateEmailError, create_admin


@pytest.fixture
def credentials() -> AdminCredentials:
    return AdminCredentials(
        full_name="  Example User  ",
        email="  Example@EXAMPLE.COM  ",
        password="a test-only passphrase",
    )


def test_create_admin_inserts_normalized_credentials(
    credentials: AdminCredentials,
) -> None:
    db = MagicMock(spec=Session)
    with (
        patch(
            "app.auth.service.hash_password", return_value="test-password-hash"
        ) as hash_password,
        patch("app.auth.service.insert_user", return_value=True) as insert_user,
    ):
        create_admin(db, credentials)

    hash_password.assert_called_once_with(credentials.password.get_secret_value())
    db.begin.assert_called_once_with()
    insert_user.assert_called_once_with(
        db,
        email="example@example.com",
        hashed_password="test-password-hash",
        full_name="Example User",
        is_admin=True,
    )
    db.begin.return_value.__exit__.assert_called_once_with(None, None, None)


def test_create_admin_rejects_duplicate_email(credentials: AdminCredentials) -> None:
    db = MagicMock(spec=Session)
    with (
        patch("app.auth.service.hash_password", return_value="test-password-hash"),
        patch("app.auth.service.insert_user", return_value=False),
        pytest.raises(DuplicateEmailError),
    ):
        create_admin(db, credentials)

    assert db.begin.return_value.__exit__.call_args.args[0] is DuplicateEmailError
