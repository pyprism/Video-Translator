"""Alembic environment, used by the app at startup and by the `alembic` command."""
from alembic import context

from app import config, db, migrations


def run() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with migrations.engine().connect() as connection:
        context.configure(connection=connection, target_metadata=db.Base.metadata,
                          render_as_batch=True, transactional_ddl=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported")
run()
