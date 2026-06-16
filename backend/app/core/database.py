"""Database engine, session factory, and FastAPI dependency.

Uses SQLAlchemy 2.0 with SQLite by default. The ``get_db`` dependency yields a
session per request and guarantees it is closed afterwards.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("docengine.db")


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


# `check_same_thread` is required for SQLite when used with FastAPI's
# threadpool. For other databases it is simply ignored.
_connect_args = (
    {"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {}
)

engine = create_engine(
    settings.database_url,
    connect_args=_connect_args,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        """Tune SQLite for concurrent API access.

        WAL lets readers (the polling frontend) proceed while a writer (e.g. a
        long doc-generation run) holds the database, and ``busy_timeout`` makes
        writers wait briefly for the lock instead of failing immediately with
        "database is locked".
        """
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")  # wait up to 10s for locks
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


def init_db() -> None:
    """Create all tables. Imported models register themselves on ``Base``."""
    # Import models so their tables are registered on the metadata before
    # ``create_all`` runs. Local import avoids a circular dependency.
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _apply_lightweight_migrations()


# Columns added to existing tables after the initial release. ``create_all``
# never alters existing tables, so for SQLite (our dev default) we add any
# missing columns in place. This keeps an already-populated docengine.db usable
# without a full migration framework.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "repositories": {
        "polling_enabled": "BOOLEAN DEFAULT 1",
        "last_commit_sha": "VARCHAR(64)",
        "last_polled_at": "DATETIME",
    },
    "staleness_flags": {
        "renamed_from": "VARCHAR(1024)",
    },
}


def _apply_lightweight_migrations() -> None:
    """Add any columns that exist on the models but not yet in the database."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in existing_tables:
                continue  # create_all already made it with every column
            present = {col["name"] for col in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name in present:
                    continue
                logger.info("Migrating: adding %s.%s", table, name)
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
