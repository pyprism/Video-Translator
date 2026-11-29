"""Migrations: new databases, databases from before Alembic, and drift between models and revisions."""
import sqlite3

import pytest
from alembic import op
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine

from app import config, db, migrations

# the schema as the app created it before Alembic
LEGACY = """
CREATE TABLE items (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, filename TEXT NOT NULL,
    size INTEGER NOT NULL, created REAL NOT NULL
);
CREATE TABLE translations (
    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    lang TEXT NOT NULL, filename TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0, error TEXT, segments TEXT, created REAL NOT NULL
);
CREATE TABLE shares (
    token TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    translation_id TEXT REFERENCES translations(id) ON DELETE CASCADE, created REAL NOT NULL
);
INSERT INTO items VALUES ('i', 'image', 'a.png', 'original.png', 1, 1);
INSERT INTO translations VALUES ('t', 'i', 'bn', 't.png', 'done', 'Done', 1, NULL, '[]', 1);
INSERT INTO shares VALUES ('s', 'i', 't', 1);
"""


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point migrations (not the app's already built engine) at an empty folder."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


def differences(path) -> list:
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as con:
            return compare_metadata(MigrationContext.configure(con), db.Base.metadata)
    finally:
        engine.dispose()


def rows(path, sql: str) -> list:
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_new_database_matches_the_models(data_dir):
    db.migrate()
    db.migrate()                       # a second start changes nothing
    assert differences(data_dir / "app.db") == []
    assert len(rows(data_dir / "app.db", "SELECT * FROM alembic_version")) == 1


def legacy_database(path) -> None:
    con = sqlite3.connect(path)
    con.executescript(LEGACY)
    con.close()


def assert_cascades(path) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("DELETE FROM items")
        assert con.execute("SELECT * FROM translations").fetchall() == []
        assert con.execute("SELECT * FROM shares").fetchall() == []
    finally:
        con.rollback()
        con.close()


def test_database_from_before_alembic_is_adopted(data_dir):
    path = data_dir / "app.db"
    legacy_database(path)
    db.migrate()
    assert rows(path, "SELECT id FROM items") == [("i",)]
    assert rows(path, "SELECT id, progress, segments FROM translations") == [("t", 1.0, "[]")]
    assert rows(path, "SELECT token FROM shares") == [("s",)]
    assert rows(path, "SELECT * FROM alembic_version")
    assert rows(path, "PRAGMA foreign_key_check") == []
    assert differences(path) == []
    assert_cascades(path)


@pytest.mark.parametrize("legacy", [True, False])
def test_later_table_rebuilds_keep_rows_and_cascades(data_dir, legacy):
    """What a batch migration does on SQLite: reflect each table, copy it, drop the old one."""
    path = data_dir / "app.db"
    if legacy:
        legacy_database(path)
    db.migrate()
    if not legacy:
        con = sqlite3.connect(path)
        con.executescript(LEGACY[LEGACY.index("INSERT"):])
        con.close()

    with migrations.engine().begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        for name in ("items", "translations", "shares"):
            with operations.batch_alter_table(name, recreate="always"):
                pass

    assert rows(path, "SELECT token FROM shares") == [("s",)]
    assert differences(path) == []
    assert_cascades(path)


def test_failed_migration_leaves_the_old_database_untouched(data_dir, monkeypatch):
    path = data_dir / "app.db"
    legacy_database(path)
    before = rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name")
    batch = op.batch_alter_table

    def fail_on_last(name, *args, **kwargs):
        if name == "shares":
            raise RuntimeError("boom")
        return batch(name, *args, **kwargs)

    monkeypatch.setattr(op, "batch_alter_table", fail_on_last)
    with pytest.raises(RuntimeError):
        db.migrate()
    assert rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name") == before
    assert rows(path, "SELECT id FROM translations") == [("t",)]
