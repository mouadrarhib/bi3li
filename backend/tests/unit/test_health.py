from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.main import app

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.parametrize("anyio_backend", ["asyncio"]),
]


async def test_health_reports_ok() -> None:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("database_error", "status_code", "body"),
    [
        (None, 200, {"status": "ok"}),
        (
            OperationalError(None, None, OSError("connection refused")),
            503,
            {"detail": "Database unavailable"},
        ),
    ],
)
async def test_database_health(
    monkeypatch: pytest.MonkeyPatch,
    database_error: OperationalError | None,
    status_code: int,
    body: dict[str, str],
) -> None:
    session = Mock(spec=Session)
    session.execute.side_effect = database_error
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: session)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health/db")

    assert response.status_code == status_code
    assert response.json() == body
    session.execute.assert_called_once()
    assert str(session.execute.call_args.args[0]) == "SELECT 1"
