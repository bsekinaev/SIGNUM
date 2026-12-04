"""Single-process local qualification runtime; not a deployment supervisor."""

import asyncio
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Self

from sqlalchemy import Engine

from signum.protocol.models import ProtocolError
from signum.providers.supervisor import SupervisedProvider
from signum.storage.delivery import Channel, DeliveryQueue
from signum.storage.delivery_lifecycle import DeliveryLifecycle
from signum.storage.engine import database_engine
from signum.storage.owner import DatabaseOwner
from signum.storage.store import AdmissionStore
from signum.storage.worker import Provider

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
            if revision != "0005_delivery":
                raise RuntimeError("database migration required")
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            mode: object = conn.exec_driver_sql("PRAGMA journal_mode").scalar_one()
            if mode != "wal":
                raise RuntimeError("database WAL required")
            if conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() != 1:
                raise RuntimeError("database foreign keys required")
            conn.rollback()
    except Exception:
        engine.dispose()
        raise RuntimeError("database not ready") from None
    return engine


class LocalRuntime:
    def __init__(self, engine: Engine, store: AdmissionStore, owner: DatabaseOwner) -> None:
        self.engine = engine
        self.store = store
        self.owner = owner
        self.delivery: DeliveryLifecycle | None = None
        self.last_tick: float | None = None
        self.failed = False
        self.stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    @classmethod
    async def start(
        cls, path: Path, providers: Mapping[Channel, Provider] | None = None
    ) -> Self:
        if not path.is_file():
            raise RuntimeError("initialize database explicitly before starting")
        owner = DatabaseOwner.acquire(path)
        engine: Engine | None = None
        runtime: Self | None = None
        try:
            engine = await asyncio.to_thread(require_database, path)
            store = await asyncio.to_thread(AdmissionStore.activate, engine)
            runtime = cls(engine, store, owner)
            await asyncio.to_thread(store.watchdog_tick)
            runtime.last_tick = time.monotonic()
            runtime.task = asyncio.create_task(runtime.watchdog())
            if providers:
                runtime.delivery = DeliveryLifecycle(
                    DeliveryQueue(store),
                    {
                        channel: SupervisedProvider(provider)
                        for channel, provider in providers.items()
                    },
                )
                runtime.delivery.start()
            return runtime
        except BaseException:
            if runtime is not None:
                await runtime.close()
            else:
                if engine is not None:
                    await asyncio.to_thread(engine.dispose)
                owner.close()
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
        delivery_safe = self.delivery is None or await asyncio.to_thread(self.delivery.stop)
        if self.task is not None:
            with suppress(asyncio.CancelledError):
                await self.task
        if not delivery_safe:
            # Keep ownership and storage until the external supervisor stops the process tree.
            raise RuntimeError("delivery shutdown unconfirmed")
        await asyncio.to_thread(self.engine.dispose)
        self.owner.close()

    def delivery_ready(self) -> bool:
        return self.delivery is None or all(
            progress.recent for progress in self.delivery.progress().values()
        )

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
