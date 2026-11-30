"""One bounded delivery step, with no configured real providers."""

from typing import Protocol

from signum.storage.delivery import Channel, DeliveryQueue, Lease, Result


class ProviderFatalError(RuntimeError):
    """Delivery must stop; retrying could create concurrent external calls."""


class Provider(Protocol):
    def deliver(self, lease: Lease) -> Result:
        """Adapters must use bounded I/O below the lease TTL and return safe outcomes."""
        ...


def run_once(queue: DeliveryQueue, channel: Channel, provider: Provider) -> bool:
    lease = queue.claim(channel)
    if lease is None:
        return False
    try:
        result = provider.deliver(lease)
    except ProviderFatalError:
        raise
    except Exception:
        # No raw exceptions or payloads persisted. Provider may have accepted.
        result = Result("UNKNOWN")
    return queue.finish(lease, result)
