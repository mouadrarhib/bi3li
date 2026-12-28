from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import DatabaseSettings


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        DatabaseSettings().url,
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3, "options": "-c timezone=UTC"},
    )
    return sessionmaker(bind=engine)


def get_db() -> Iterator[Session]:
    session_factory = get_session_factory()
    with session_factory() as session:
        yield session
