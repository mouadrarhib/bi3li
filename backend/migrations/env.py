from alembic import context
from sqlalchemy import Connection, create_engine
from sqlalchemy.pool import NullPool

from app.ai_admin import models as ai_admin_models  # noqa: F401
from app.assistance import models as assistance_models  # noqa: F401
from app.auth import models as auth_models  # noqa: F401
from app.commercial import models as commercial_models  # noqa: F401
from app.contacts import models as contact_models  # noqa: F401
from app.conversations import models as conversation_models  # noqa: F401
from app.core.config import DatabaseSettings
from app.customer_data import models as customer_data_models  # noqa: F401
from app.customer_intelligence import models as intelligence_models  # noqa: F401
from app.db.base import Base
from app.labels import models as label_models  # noqa: F401
from app.notifications import models as notification_models  # noqa: F401
from app.notifications import push_models  # noqa: F401
from app.operations import models as operations_models  # noqa: F401
from app.reply_suggestions import batch_models  # noqa: F401
from app.reply_suggestions import models as reply_models  # noqa: F401
from app.resource_library import models as resource_models  # noqa: F401
from app.resource_recommendations import models as recommendation_models  # noqa: F401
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


def migrate_connection(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied = context.config.attributes.get("connection")
    if supplied is not None:
        migrate_connection(supplied)
        return
    engine = create_engine(DatabaseSettings().url, poolclass=NullPool)
    with engine.connect() as connection:
        migrate_connection(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
