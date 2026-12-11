"""Isolate provider I/O in a spawned child. Never send from an API/DB thread."""

import multiprocessing
import time
from multiprocessing.connection import Connection
from typing import cast, get_args

from signum.storage.delivery import Lease, Outcome, Result
from signum.storage.worker import Provider, ProviderFatalError

DEFAULT_DEADLINE_SECONDS = 20.0
MAX_DEADLINE_SECONDS = 30.0
REAP_SECONDS = 2.0
MAX_RESULT_BYTES = 64


def _child(provider: Provider, lease: Lease, output: Connection) -> None:
    try:
        try:
            result = provider.deliver(lease)
            safe = Result(result.outcome, result.retry_after_ms, result.hold)
        except Exception:
            safe = Result("UNKNOWN")
        output.send_bytes(f"{safe.outcome}:{safe.retry_after_ms}:{int(safe.hold)}".encode("ascii"))
    except Exception:
        # No provider exceptions, credentials, or payloads in logs or IPC.
        pass
    finally:
        output.close()


def _decode(raw: bytes) -> Result:
    try:
        outcome, delay, hold = raw.decode("ascii").split(":")
        if outcome not in get_args(Outcome) or not delay.isdecimal() or hold not in ("0", "1"):
            return Result("UNKNOWN")
        return Result(cast(Outcome, outcome), int(delay), hold == "1")
    except (ValueError, OverflowError):
        return Result("UNKNOWN")


class SupervisedProvider:
    """Only trusted, picklable provider instances; no network or DB in parent."""

    def __init__(
        self, provider: Provider, *, deadline_seconds: float = DEFAULT_DEADLINE_SECONDS
    ) -> None:
        if not 0 < deadline_seconds <= MAX_DEADLINE_SECONDS:
            raise ValueError("invalid provider deadline")
        self._provider = provider
        self._deadline = deadline_seconds

    def deliver(self, lease: Lease) -> Result:
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_child, args=(self._provider, lease, sender))
        started = False
        deadline = time.monotonic() + self._deadline
        try:
            process.start()
            started = True
            sender.close()
            process.join(max(0.0, deadline - time.monotonic()))
            if process.is_alive():
                # An external provider might have accepted before termination.
                return Result("UNKNOWN")
            if process.exitcode != 0 or time.monotonic() > deadline:
                return Result("UNKNOWN")
            if not receiver.poll(0):
                return Result("UNKNOWN")
            return _decode(receiver.recv_bytes(MAX_RESULT_BYTES))
        except (OSError, EOFError, ValueError, RuntimeError):
            return Result("UNKNOWN")
        finally:
            sender.close()
            receiver.close()
            try:
                if started and process.is_alive():
                    process.terminate()
                    process.join(REAP_SECONDS)
                    if process.is_alive():
                        process.kill()
                        process.join(REAP_SECONDS)
                    if process.is_alive():
                        raise RuntimeError("child still alive")
                process.close()
            except (OSError, RuntimeError, ValueError):
                # If cleanup cannot be verified, no more sends in this channel.
                raise ProviderFatalError("provider process cleanup failed") from None
