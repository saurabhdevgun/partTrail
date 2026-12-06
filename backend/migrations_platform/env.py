"""Alembic environment for the platform database (the company directory)."""

from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import Settings

config = context.config


def database_url() -> str:
    # Tests pass the URL in attributes; otherwise the admin login on the platform database.
    url = config.attributes.get("database_url")
    if url:
        return str(url)
    return Settings.from_env().admin_url


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            transactional_ddl=True,
            # Its own table: an old development database may still have alembic_version.
            version_table="alembic_platform_version",
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline SQL generation is not supported: the migrations are SQL files.")
run_migrations_online()
