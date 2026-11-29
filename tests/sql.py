"""Raw SQL for tests, so the database file is checked independently of the models."""
import sqlite3
from contextlib import contextmanager

from app import config


@contextmanager
def _connect():
    con = sqlite3.connect(config.DATA_DIR / "app.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def one(sql: str, *args) -> sqlite3.Row | None:
    with _connect() as con:
        return con.execute(sql, args).fetchone()


def all_(sql: str, *args) -> list[sqlite3.Row]:
    with _connect() as con:
        return con.execute(sql, args).fetchall()


def execute(sql: str, *args) -> int:
    with _connect() as con:
        return con.execute(sql, args).rowcount
