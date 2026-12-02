"""Read-only delivery health; counts do not imply recipient receipt."""

import time
from dataclasses import dataclass
from threading import Event, Lock

from sqlalchemy.exc import SQLAlchemyError

from signum.protocol.models import ProtocolError
from signum.storage.delivery import Channel, DeliveryQueue
from signum.storage.store import AdmissionStore
from signum.storage.worker import Provider, run_once

MAX_PROGRESS_AGE_SECONDS = 40.0
OVERDUE_MS = 60_000


@dataclass(frozen=True)
class QueueHealth:
    pending: int
    inflight: int
    expired_or_unfenced: int
    terminal_unknown: int
    permanent_failures: int
    accepted: int
    due: int
    overdue: int
    unknown_schedule_age: int


def queue_health(store: AdmissionStore, channel: Channel) -> QueueHealth:
    if channel not in ("telegram", "email"):
        raise ValueError("invalid channel")
    try:
        with store.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN")
            now = store._now(conn)
            values = conn.exec_driver_sql(
                """
                SELECT
                    count(CASE WHEN state IN ('QUEUED','RETRY') OR
                        (state='UNKNOWN' AND due_ms IS NOT NULL) THEN 1 END),
                    count(CASE WHEN state='INFLIGHT' THEN 1 END),
                    count(CASE WHEN state='INFLIGHT' AND
                        (lease_epoch!=? OR lease_until_ms<=?) THEN 1 END),
                    count(CASE WHEN state='UNKNOWN' AND due_ms IS NULL THEN 1 END),
                    count(CASE WHEN state='PERM_FAILED' THEN 1 END),
                    count(CASE WHEN state='ACCEPTED' THEN 1 END)
                FROM notification_outbox WHERE channel=?
                """,
                (store.epoch, now, channel),
            ).one()
            schedule = conn.exec_driver_sql(
                """
                WITH pending AS (
                    SELECT o.state,o.schedule_epoch,o.due_ms,e.epoch,e.observed_ms
                    FROM notification_outbox o JOIN incident_events e USING(event_id)
                    WHERE o.channel=? AND (
                        o.state IN ('QUEUED','RETRY')
                        OR (o.state='UNKNOWN' AND o.due_ms IS NOT NULL)
                    )
                ), ages AS (
                    SELECT CASE
                        WHEN state='QUEUED' AND epoch=? THEN observed_ms
                        WHEN state!='QUEUED' AND schedule_epoch=? THEN due_ms
                        ELSE NULL END AS eligible_ms,
                        state FROM pending
                )
                SELECT
                    count(CASE WHEN state='QUEUED' OR eligible_ms<=? THEN 1 END),
                    count(CASE WHEN eligible_ms<=? THEN 1 END),
                    count(CASE WHEN eligible_ms IS NULL THEN 1 END)
                FROM ages
                """,
                (channel, store.epoch, store.epoch, now, now - OVERDUE_MS),
            ).one()
            counts: list[int] = []
            for value in (*values, *schedule):
                if type(value) is not int or value < 0:
                    raise ProtocolError("UNAVAILABLE")
                counts.append(value)
            return QueueHealth(*counts)
    except SQLAlchemyError:
        raise ProtocolError("UNAVAILABLE") from None


@dataclass(frozen=True)
class Progress:
    running: bool
    failed: bool
    recent: bool


class ChannelLoop:
    """One explicitly owned loop per channel; separate threads may run independently."""

    def __init__(self, queue: DeliveryQueue, channel: Channel, provider: Provider) -> None:
        self.queue = queue
        self.channel = channel
        self.provider = provider
        self._lock = Lock()
        self._running = False
        self._failed = False
        self._last_progress: float | None = None

    def progress(self) -> Progress:
        with self._lock:
            age = (
                time.monotonic() - self._last_progress
                if self._last_progress is not None
                else float("inf")
            )
            return Progress(
                self._running,
                self._failed,
                self._running and not self._failed and 0 <= age <= MAX_PROGRESS_AGE_SECONDS,
            )

    def run(self, stop: Event, *, interval_seconds: float = 2.0) -> None:
        if not 0 < interval_seconds <= 5:
            raise ValueError("invalid delivery poll interval")
        with self._lock:
            if self._running:
                raise RuntimeError("channel loop already running")
            if self._failed:
                raise RuntimeError("failed channel requires operator intervention")
            self._running = True
            self._last_progress = None
        try:
            while not stop.is_set():
                run_once(self.queue, self.channel, self.provider)
                with self._lock:
                    self._last_progress = time.monotonic()
                stop.wait(interval_seconds)
        except Exception:
            with self._lock:
                self._failed = True
            raise RuntimeError("delivery loop failed") from None
        finally:
            with self._lock:
                self._running = False
