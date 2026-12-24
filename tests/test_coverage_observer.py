"""Contract checks for the one-shot LAB-only observer, not production components."""

import runpy
from pathlib import Path

import pytest

OBSERVER = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/e2e/coverage_observer.py")
)


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b'{"status":"not_ready","status":"ok","reason":"no_recorded_history_gap"}',
        b" " * 8193,
        b"[" * 1500 + b"]" * 1500,
    ],
)
def test_malformed_or_ambiguous_health_is_unknown(raw: bytes) -> None:
    assert OBSERVER["parse_health"](200, raw) == "UNKNOWN"


def test_mixed_transport_observations_are_unknown() -> None:
    coverage = (200, {"status": "ok", "reason": "no_recorded_history_gap"})
    assert OBSERVER["classify"]("REFUSED", coverage) == "UNKNOWN"
