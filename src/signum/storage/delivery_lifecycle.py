"""Explicit owner of independent delivery loops; no implicit network activation."""

import time
from collections.abc import Mapping
from threading import Event, Lock, Thread

from signum.storage.delivery import Channel, DeliveryQueue
from signum.storage.delivery_health import ChannelLoop, Progress
from signum.storage.worker import Provider

STOP_BUDGET_SECONDS = 40.0


class DeliveryLifecycle:
    """One-use owner. Stop/join before disposing storage or replacing the epoch."""

    def __init__(self, queue: DeliveryQueue, providers: Mapping[Channel, Provider]) -> None:
        if not providers or any(c not in ("telegram", "email") for c in providers):
            raise ValueError("invalid delivery channels")
        self._loops = {
            channel: ChannelLoop(queue, channel, provider)
            for channel, provider in providers.items()
        }
        self._stop = Event()
        self._lock = Lock()
        self._started = False
        self._threads: dict[Channel, Thread] = {}

    def _run(self, loop: ChannelLoop) -> None:
        try:
            loop.run(self._stop)
        except Exception:
            # ChannelLoop records failure; no exception text or secrets in logs.
            return

    def start(self) -> None:
        with self._lock:
            if self._started or self._stop.is_set():
                raise RuntimeError("delivery lifecycle is single use")
            self._started = True
            try:
                for channel, loop in self._loops.items():
                    thread = Thread(target=self._run, args=(loop,), name=f"signum-{channel}")
                    thread.start()
                    self._threads[channel] = thread
            except Exception:
                self._stop.set()
                raise RuntimeError("delivery start failed; stop required") from None

    def progress(self) -> dict[Channel, Progress]:
        return {channel: loop.progress() for channel, loop in self._loops.items()}

    def stop(self, *, timeout_seconds: float = STOP_BUDGET_SECONDS) -> bool:
        if not 0 <= timeout_seconds <= STOP_BUDGET_SECONDS:
            raise ValueError("invalid delivery shutdown budget")
        with self._lock:
            self._stop.set()
            threads = tuple(self._threads.values())
        deadline = time.monotonic() + timeout_seconds
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        # A failed loop may have an unreaped child even after its thread exits.
        return all(not thread.is_alive() for thread in threads) and all(
            not progress.failed for progress in self.progress().values()
        )
