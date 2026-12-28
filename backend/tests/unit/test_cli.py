import getpass
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from app.auth.service import DuplicateEmailError
from app.cli import run_create_admin

TEST_PASSWORD = "a test-only passphrase"


@pytest.mark.parametrize(
    ("service_error", "status", "message"),
    [
        (None, 0, "Admin created."),
        (DuplicateEmailError(), 1, "An account with that email already exists."),
        (
            OperationalError(None, None, OSError("connection refused")),
            1,
            "Could not create the admin.",
        ),
    ],
    ids=["created", "duplicate", "database-error"],
)
def test_create_admin_cli(
    capsys: pytest.CaptureFixture[str],
    service_error: Exception | None,
    status: int,
    message: str,
) -> None:
    with (
        patch("builtins.input", side_effect=["Example User", "Admin@EXAMPLE.COM"]),
        patch(
            "app.cli.getpass.getpass", side_effect=[TEST_PASSWORD, TEST_PASSWORD]
        ) as prompt,
        patch("app.cli.get_session_factory") as factory,
        patch("app.cli.create_admin", side_effect=service_error) as create_admin,
    ):
        result = run_create_admin()

    output = capsys.readouterr()
    assert result == status
    assert message in (output.out if status == 0 else output.err)
    assert TEST_PASSWORD not in output.out + output.err
    assert prompt.call_count == 2
    session, credentials = create_admin.call_args.args
    assert session is factory.return_value.return_value.__enter__.return_value
    assert credentials.email == "admin@example.com"


@pytest.mark.parametrize(
    ("name", "email", "password", "confirmation", "message"),
    [
        (" ", "admin@example.com", TEST_PASSWORD, TEST_PASSWORD, "full_name:"),
        ("Example User", "invalid", TEST_PASSWORD, TEST_PASSWORD, "email:"),
        ("Example User", "admin@example.com", "short", "short", "password:"),
        ("Example User", "admin@example.com", " " * 15, " " * 15, "password:"),
        (
            "Example User", "admin@example.com", TEST_PASSWORD, "different",
            "Passwords do not match.",
        ),
    ],
    ids=["blank-name", "invalid-email", "short-password", "blank-password", "mismatch"],
)
def test_create_admin_rejects_invalid_credentials(
    capsys: pytest.CaptureFixture[str],
    name: str,
    email: str,
    password: str,
    confirmation: str,
    message: str,
) -> None:
    with (
        patch("builtins.input", side_effect=[name, email]),
        patch("app.cli.getpass.getpass", side_effect=[password, confirmation]),
        patch("app.cli.get_session_factory") as factory,
    ):
        result = run_create_admin()

    output = capsys.readouterr()
    assert result == 1
    assert message in output.err
    assert password not in output.out + output.err
    factory.assert_not_called()


def test_create_admin_aborts_if_password_cannot_be_hidden(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch("builtins.input", side_effect=["Example User", "admin@example.com"]),
        patch("app.cli.getpass.getpass", side_effect=getpass.GetPassWarning),
        patch("app.cli.get_session_factory") as factory,
    ):
        result = run_create_admin()

    assert result == 1
    assert "Cannot hide password input" in capsys.readouterr().err
    factory.assert_not_called()
