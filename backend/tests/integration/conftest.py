"""Share an isolated PostgreSQL cluster across integration tests."""

import os
import pwd
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool


@contextmanager
def isolated_postgres(revision: str = "head"):
    # A private Unix socket and data directory; no TCP listener or configured database.
    with TemporaryDirectory(prefix="bi3li-pg-") as directory:
        data = Path(directory) / "data"
        subprocess.run(
            [
                "initdb",
                "-D",
                data,
                "--auth-local=peer",
                "--auth-host=reject",
                "--no-locale",
                "-E",
                "UTF8",
            ],
            check=True,
        )
        ctl = ["pg_ctl", "-D", data, "-w"]
        subprocess.run(
            [
                *ctl,
                "-l",
                Path(directory) / "postgres.log",
                "-o",
                f"-h '' -k '{directory}'",
                "start",
            ],
            check=True,
        )
        url = URL.create(
            "postgresql+psycopg",
            username=pwd.getpwuid(os.getuid()).pw_name,
            database="postgres",
            query={"host": directory},
        )
        engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
        try:
            config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
            config.set_main_option("path_separator", "os")
            with engine.begin() as connection:
                if not data.samefile(
                    connection.exec_driver_sql("SHOW data_directory").scalar_one()
                ):
                    raise RuntimeError("Refusing to migrate a non-test PostgreSQL cluster.")
                config.attributes["connection"] = connection
                command.upgrade(config, revision)
                if revision == "head":
                    command.check(config)
            yield engine, config
        finally:
            engine.dispose()
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


@pytest.fixture(scope="session")
def postgres():
    with isolated_postgres() as (engine, _):
        yield engine


@pytest.fixture(scope="session")
def sessions(postgres):
    return sessionmaker(bind=postgres)


@pytest.fixture
def postgres_at():
    return isolated_postgres
