"""Run one serialized schema upgrade using the migration database role."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.core.config import DatabaseSettings


def main() -> None:
    config = Config("alembic.ini")
    engine = create_engine(DatabaseSettings().url, hide_parameters=True)
    with engine.connect() as connection:
        acquired = connection.scalar(text("SELECT pg_try_advisory_lock(621220120002)"))
        if not acquired:
            raise SystemExit("Another Bi3Li migration is running.")
        connection.execute(text("SET lock_timeout = '5s'"))
        connection.commit()
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        with connection.begin():
            connection.execute(text(
                "REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM bi3li_app"
            ))


if __name__ == "__main__":
    main()
