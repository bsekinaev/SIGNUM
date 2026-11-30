"""Single-process local qualification runtime; not a deployment supervisor."""

import asyncio
import time
from contextlib import suppress
from pathlib import Path
from typing import Self

from sqlalchemy import Engine

from signum.protocol.models import ProtocolError
from signum.storage.engine import database_engine
from signum.storage.store import AdmissionStore

WATCHDOG_INTERVAL = 2.0
WATCHDOG_MAX_AGE = 7.0


def require_database(path: Path) -> Engine:
    if not path.is_file():
        raise RuntimeError("initialize database explicitly before starting")
    engine = database_engine(path)
    try:
        with engine.connect() as conn:
            revision: object = conn.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
            if revision != "0004_components":
                raise RuntimeError("database migration required")
            mode: object = conn.exec_driver_sql("PRAGMA journal_mode").scalar_one()
            if mode != "wal":
                raise RuntimeError("database WAL required")
    except Exception:
        engine.dispose()
        raise RuntimeError("database not ready") from None
    return engine


class LocalRuntime:
    def __init__(self, engine: Engine, store: AdmissionStore) -> None:
        self.engine = engine
        self.store = store
        self.last_tick: float | None = None
        self.failed = False
        self.stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    @classmethod
    async def start(cls, path: Path) -> Self:
        engine = await asyncio.to_thread(require_database, path)
        try:
            store = await asyncio.to_thread(AdmissionStore.activate, engine)
            runtime = cls(engine, store)
            await asyncio.to_thread(store.watchdog_tick)
            runtime.last_tick = time.monotonic()
            runtime.task = asyncio.create_task(runtime.watchdog())
            return runtime
        except BaseException:
            await asyncio.to_thread(engine.dispose)
            raise

    async def watchdog(self) -> None:
        try:
            while not self.stop.is_set():
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=WATCHDOG_INTERVAL)
                except TimeoutError:
                    await asyncio.to_thread(self.store.watchdog_tick)
                    self.last_tick = time.monotonic()
        except Exception:
            self.failed = True

    async def close(self) -> None:
        self.stop.set()
        if self.task is not None:
            with suppress(asyncio.CancelledError):
                await self.task
        await asyncio.to_thread(self.engine.dispose)

    async def ready(self) -> bool:
        if (
            self.failed
            or self.stop.is_set()
            or self.task is None
            or self.task.done()
            or self.last_tick is None
            or not 0 <= time.monotonic() - self.last_tick <= WATCHDOG_MAX_AGE
        ):
            return False
        try:
            await asyncio.to_thread(self.store.check_epoch)
        except ProtocolError:
            return False
        return (
            not self.failed
            and not self.stop.is_set()
            and not self.task.done()
            and 0 <= time.monotonic() - self.last_tick <= WATCHDOG_MAX_AGE
        )
