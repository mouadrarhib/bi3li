from unittest.mock import patch

import pytest
from psycopg.errors import DuplicateDatabase

from app.core.config import DatabaseSettings
from app.db.create_database import main


@pytest.mark.parametrize(
    ("existing_row", "create_error", "expected_message"),
    [
        ((1,), None, "Database unit_db already exists."),
        (None, None, "Created database unit_db."),
        (None, DuplicateDatabase, "Database unit_db already exists."),
    ],
    ids=["already-exists", "created", "created-concurrently"],
)
def test_create_database_is_idempotent(
    capsys: pytest.CaptureFixture[str],
    existing_row: tuple[int] | None,
    create_error: type[DuplicateDatabase] | None,
    expected_message: str,
) -> None:
    settings = DatabaseSettings(
        _env_file=None, name="unit_db", user="unit_user", password="unit-placeholder"
    )
    with (
        patch("app.db.create_database.DatabaseSettings", return_value=settings),
        patch("app.db.create_database.psycopg.connect") as connect,
    ):
        connection = connect.return_value.__enter__.return_value
        lookup = connection.execute.return_value
        lookup.fetchone.return_value = existing_row
        connection.execute.side_effect = [lookup, create_error]

        main()

    assert capsys.readouterr().out.strip() == expected_message
    assert connect.call_args.kwargs["dbname"] == "postgres"
    assert connect.call_args.kwargs["autocommit"] is True
    lookup_call, *create_calls = connection.execute.call_args_list
    assert lookup_call.args[1] == ("unit_db",)
    if existing_row is None:
        (create_call,) = create_calls
        assert create_call.args[0].as_string() == 'CREATE DATABASE "unit_db"'
    else:
        assert not create_calls
