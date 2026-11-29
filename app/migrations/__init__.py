"""Alembic revisions and the engine they run on."""
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import NullPool


def engine() -> Engine:
    """Foreign keys stay off: SQLite batch migrations rebuild tables, and dropping the old
    copy would otherwise cascade-delete the rows that refer to it."""
    from .. import db

    migration_engine = create_engine(db.url(), connect_args={"timeout": 30}, poolclass=NullPool)

    # pysqlite does not wrap DDL in a transaction on its own; this makes a failed migration roll back.
    @event.listens_for(migration_engine, "connect")
    def _manual_transactions(connection, _record):
        connection.isolation_level = None

    @event.listens_for(migration_engine, "begin")
    def _begin(connection):
        connection.exec_driver_sql("BEGIN")

    return migration_engine
