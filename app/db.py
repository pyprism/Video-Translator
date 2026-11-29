"""SQLite storage through SQLAlchemy. Schema changes are Alembic revisions in app/migrations/."""
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import REAL, ForeignKey, Text, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from . import config

MIGRATIONS = Path(__file__).parent / "migrations"


class Base(DeclarativeBase):
    type_annotation_map = {str: Text, str | None: Text, float: REAL}


class Item(Base):
    __tablename__ = "items"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    filename: Mapped[str]
    size: Mapped[int]
    created: Mapped[float]


class Translation(Base):
    __tablename__ = "translations"

    id: Mapped[str] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"))
    lang: Mapped[str]
    filename: Mapped[str]
    status: Mapped[str]
    stage: Mapped[str]
    progress: Mapped[float] = mapped_column(default=0, server_default=text("0"))
    error: Mapped[str | None]
    segments: Mapped[str | None]
    created: Mapped[float]


class Share(Base):
    __tablename__ = "shares"

    token: Mapped[str] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"))
    translation_id: Mapped[str | None] = mapped_column(ForeignKey("translations.id", ondelete="CASCADE"))
    created: Mapped[float]


def url() -> str:
    return f"sqlite:///{config.DATA_DIR / 'app.db'}"


# NullPool: a connection per session, so nothing holds the database file open between requests.
engine = create_engine(url(), connect_args={"timeout": 30}, poolclass=NullPool)


@event.listens_for(engine, "connect")
def _enforce_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys = ON")      # off by default in SQLite; cascades need it


_sessions = sessionmaker(engine, expire_on_commit=False)    # rows stay readable after the session


@contextmanager
def session():
    """One transaction: commits on success, rolls back on error."""
    with _sessions.begin() as s:
        yield s


def get(model: type[Base], key: str):
    with session() as s:
        return s.get(model, key)


def first(statement):
    with session() as s:
        return s.scalars(statement).first()


def all_(statement) -> list:
    with session() as s:
        return list(s.scalars(statement))


def add(row: Base) -> None:
    with session() as s:
        s.add(row)


def execute(statement) -> int:
    """Run one insert, update or delete. Returns the number of rows changed."""
    with session() as s:
        return s.execute(statement).rowcount


def migrate() -> None:
    """Bring the database up to the newest revision."""
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    command.upgrade(alembic_config, "head")


def init() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    migrate()
    with engine.connect() as con:
        con.exec_driver_sql("PRAGMA journal_mode = WAL")    # stored in the file
