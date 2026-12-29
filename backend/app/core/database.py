from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for all ORBIT SQLAlchemy models."""


def _ensure_sqlite_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///"):
        raw_path = database_url.replace("sqlite:///", "", 1)
        if raw_path and raw_path != ":memory:":
            Path(raw_path).resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str):
    _ensure_sqlite_dir(database_url)
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


settings = get_settings()
engine = create_db_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(target_engine: Engine | None = None) -> None:
    # Ensure all ORM entities are registered on Base.metadata
    from app.models import entities  # noqa: F401

    db_engine = target_engine or engine
    Base.metadata.create_all(bind=db_engine)
    if db_engine.dialect.name == "sqlite":
        with db_engine.begin() as connection:
            paired_device_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(paired_devices)").all()
            }
            if "token_hash" not in paired_device_columns:
                connection.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN token_hash VARCHAR(64)")
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_paired_devices_token_hash "
                "ON paired_devices (token_hash)"
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS tool_executions_no_update
                BEFORE UPDATE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END
                """
            )
            connection.exec_driver_sql(
                """
                CREATE TRIGGER IF NOT EXISTS tool_executions_no_delete
                BEFORE DELETE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END
                """
            )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
