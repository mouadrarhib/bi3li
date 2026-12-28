import psycopg
from psycopg import sql
from psycopg.errors import DuplicateDatabase

from app.core.config import DatabaseSettings


def main() -> None:
    settings = DatabaseSettings()
    with psycopg.connect(
        host=settings.host,
        port=settings.port,
        dbname="postgres",
        user=settings.user,
        password=settings.password.get_secret_value(),
        connect_timeout=3,
        autocommit=True,
    ) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (settings.name,)
        ).fetchone()
        if exists:
            print(f"Database {settings.name} already exists.")
            return

        try:
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(settings.name))
            )
        except DuplicateDatabase:
            print(f"Database {settings.name} already exists.")
        else:
            print(f"Created database {settings.name}.")


if __name__ == "__main__":
    main()
