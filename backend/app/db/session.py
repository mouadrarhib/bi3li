from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine, event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import DatabaseSettings
from app.operations.telemetry import record_storage_failure


def _report_postgres_storage_error(context: ExceptionContext) -> None:
    if getattr(context.original_exception, "sqlstate", None) in ("53100", "58030"):
        record_storage_failure("database")


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        DatabaseSettings().url,
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3, "options": "-c timezone=UTC -c synchronous_commit=on"},
    )
    event.listen(engine, "handle_error", _report_postgres_storage_error)
    return sessionmaker(bind=engine)


def get_db() -> Iterator[Session]:
    session_factory = get_session_factory()
    with session_factory() as session:
        yield session
