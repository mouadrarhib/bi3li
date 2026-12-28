from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.auth import models as auth_models  # noqa: F401
from app.contacts import models as contact_models  # noqa: F401
from app.conversations import models as conversation_models  # noqa: F401
from app.core.config import DatabaseSettings
from app.db.base import Base
from app.transcription import models as transcription_models  # noqa: F401
from app.whatsapp import models as whatsapp_models  # noqa: F401

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=DatabaseSettings().url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(DatabaseSettings().url, poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
