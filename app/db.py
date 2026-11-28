"""SQLite storage for library items, their translations and public share links."""
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, filename TEXT NOT NULL,
    size INTEGER NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS translations (
    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    lang TEXT NOT NULL, filename TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0, error TEXT, segments TEXT, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
    token TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    translation_id TEXT REFERENCES translations(id) ON DELETE CASCADE, created REAL NOT NULL
);
"""


@contextmanager
def connect():
    con = sqlite3.connect(config.DATA_DIR / "app.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:       # commit on success, roll back on error
            yield con
    finally:
        con.close()


def init() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)


def one(sql: str, *args) -> sqlite3.Row | None:
    with connect() as con:
        return con.execute(sql, args).fetchone()


def all_(sql: str, *args) -> list[sqlite3.Row]:
    with connect() as con:
        return con.execute(sql, args).fetchall()


def execute(sql: str, *args) -> int:
    with connect() as con:
        return con.execute(sql, args).rowcount
