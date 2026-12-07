"""Stable sample ID for the explicit ordered-v1 semantic profile."""

import hashlib


def sample_identity(boot_id: str, component: str, checked_uptime: int) -> str:
    # Called only with validated wire fields and a fixed component name.
    key = f"signum-ordered-v1:{boot_id}:{component}:{checked_uptime}"
    return hashlib.sha256(key.encode("ascii")).hexdigest()[:32]
