"""Alembic environment.

The database URL is read from the environment (DATABASE_MIGRATION_URL, else
DATABASE_URL). Tests can pass one through config.attributes["url"].
Migrations are run with the alembic command; the application never creates tables.
"""

from logging.config import fileConfig

from alembic import context
from app.config import settings
from app.db import models  # noqa: F401  (importing registers the tables)
from app.db.base import Base
from app.db.session import normalize_database_url
from sqlalchemy import create_engine, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_url() -> str:
    url = config.attributes.get("url")

    if not url:
        secret = settings.database_migration_url or settings.database_url
        url = secret.get_secret_value() if secret else None

    if not url or not url.strip():
        raise SystemExit(
            "Set DATABASE_URL (or DATABASE_MIGRATION_URL) before running migrations."
        )

    return url


def run_migrations_offline() -> None:
    """Write the SQL without connecting (alembic upgrade head --sql)."""

    context.configure(
        url=normalize_database_url(get_url()).render_as_string(hide_password=False),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = normalize_database_url(get_url())
    engine = create_engine(
        url,
        poolclass=pool.NullPool,
        hide_parameters=True,
        # Fail in seconds, not minutes, if the database cannot be reached.
        connect_args=(
            {"connect_timeout": 10} if url.get_backend_name() == "postgresql" else {}
        ),
    )

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
