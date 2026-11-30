"""Cross-language wire smoke using the CUDY-pinned native ucode interpreter."""

import subprocess
from pathlib import Path

from signum.protocol.models import Heartbeat, ProtocolError, parse_wire

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts" / "v1"
FIXTURES = CONTRACT / "fixtures" / "valid"


def native_body(mode: str) -> bytes:
    return subprocess.run(
        ["ucode", str(CONTRACT / "native" / "wire-smoke.uc"), str(FIXTURES), mode],
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout


def main() -> None:
    expected = parse_wire(Heartbeat, (FIXTURES / "heartbeat.json").read_bytes())
    actual = parse_wire(Heartbeat, native_body("valid"))
    if actual != expected:
        raise RuntimeError("native producer differs from canonical fixture")
    try:
        parse_wire(Heartbeat, native_body("invalid"))
    except ProtocolError as exc:
        if str(exc) != "INVALID_BODY":
            raise
    else:
        raise RuntimeError("invalid native observation was accepted")
    print("Native ucode wire interoperability smoke: PASS")


if __name__ == "__main__":
    main()
