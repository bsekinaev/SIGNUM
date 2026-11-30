"""Internal bounded watchdog loop, independent of heartbeat requests."""

from threading import Event

from signum.storage.store import AdmissionStore


def run_watchdog(
    store: AdmissionStore, stop: Event, *, interval_seconds: float = 5, max_ticks: int | None = None
) -> int:
    """Stop on failure; supervisor must report the monitoring gap, never hide it."""
    if not 0 < interval_seconds <= 5 or (max_ticks is not None and max_ticks < 1):
        raise ValueError("invalid watchdog schedule")
    ticks = 0
    while not stop.is_set():
        store.watchdog_tick()
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        stop.wait(interval_seconds)
    return ticks
