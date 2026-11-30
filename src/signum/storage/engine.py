"""Explicit initialization and migrations for a local durable SQLite database."""

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Engine, create_engine, event

BUSY_TIMEOUT_MS = 1000


def database_engine(path: Path) -> Engine:
    if str(path) == ":memory:":
        raise ValueError("a local file database is required")
    engine = create_engine(
        URL.create("sqlite", database=str(path.resolve())),
        hide_parameters=True,
        connect_args={"timeout": BUSY_TIMEOUT_MS / 1000},
    )

    @event.listens_for(engine, "connect")
    def configure(connection: sqlite3.Connection, record: object) -> None:
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=FULL")
            cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        finally:
            cursor.close()

    return engine


def migrate(engine: Engine, revision: str = "head") -> None:
    """Explicit maintenance operation; never invoked implicitly by requests."""
    with engine.connect() as conn:
        mode: object = conn.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one()
        if mode != "wal":
            raise RuntimeError("SQLite WAL unavailable")
        conn.commit()
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            cfg = Config()
            cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, revision)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
