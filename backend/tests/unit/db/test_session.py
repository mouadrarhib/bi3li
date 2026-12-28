from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from app.db.session import get_db


@pytest.mark.parametrize("request_fails", [False, True])
def test_get_db_closes_session(request_fails: bool) -> None:
    session = MagicMock(spec=Session)
    session.__enter__.return_value = session
    dependency = contextmanager(get_db)

    with patch("app.db.session.get_session_factory", return_value=lambda: session):
        if request_fails:
            with pytest.raises(RuntimeError, match="request failed"), dependency():
                raise RuntimeError("request failed")
        else:
            with dependency() as request_session:
                assert request_session is session

    session.__exit__.assert_called_once()
