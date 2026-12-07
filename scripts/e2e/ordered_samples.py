"""Real HTTP qualification of bounded ordered sample state; source samples are synthetic."""

import hashlib
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from system import BOOT, GATEWAY, NAMES, Lab, report

SECOND_BOOT = "c" * 32
THIRD_BOOT = "d" * 32


def identity(boot: str, checked: int) -> str:
    # Independent contract implementation, not import from the tested server.
    key = f"signum-ordered-v1:{boot}:main:{checked}"
    return hashlib.sha256(key.encode("ascii")).hexdigest()[:32]


def session(lab: Lab, boot: str) -> str:
    return str(
        lab.post("session", {"schema_version": 1, "gateway_id": GATEWAY, "boot_id": boot})[
            "session_id"
        ]
    )


def beat(
    lab: Lab,
    sid: str,
    boot: str,
    seq: int,
    uptime: int,
    checked: int | None,
    *,
    status: str = "DOWN",
    sample_id: str | None = None,
) -> None:
    challenge = lab.post(
        "challenge",
        {"schema_version": 1, "gateway_id": GATEWAY, "session_id": sid, "sequence": seq},
    )
    observations = {name: {"status": "UNKNOWN"} for name in NAMES}
    if checked is not None:
        observations["main"] = {
            "status": status,
            "sample": {
                "sample_id": sample_id if sample_id is not None else identity(boot, checked),
                "age_seconds": uptime - checked,
            },
        }
    result = lab.post(
        "heartbeat",
        {
            "schema_version": 1,
            "gateway_id": GATEWAY,
            "boot_id": boot,
            "session_id": sid,
            "challenge": challenge["challenge"],
            "sequence": seq,
            "gateway_version": "ordered-lab",
            "uptime_seconds": uptime,
            "observations": observations,
        },
    )
    assert result == {"schema_version": 1, "sequence": seq, "status": "ACCEPTED"}
    # Keep real admission rate below the configured request budget.
    time.sleep(0.35)


def evidence(lab: Lab) -> str:
    return str(lab.query("SELECT status FROM component_evidence WHERE component='main'")[0][0])


def watermark(lab: Lab) -> int:
    return int(lab.query("SELECT checked_uptime FROM ordered_samples WHERE component='main'")[0][0])


def exercise(lab: Lab) -> None:
    lab.cli("init-db", str(lab.db))
    lab.token = lab.cli("provision", str(lab.db), GATEWAY, "--ordered-samples")
    assert len(lab.token) == 43
    lab.launch()
    sid = session(lab, BOOT)
    for seq in range(1, 4):
        beat(lab, sid, BOOT, seq, 300 + seq, 300 + seq)
        if seq < 3:
            assert not lab.active()
    assert lab.active() == {"MAIN_VPN_DOWN"}
    assert watermark(lab) == 303
    before = lab.query("SELECT expires_ms FROM ordered_samples")
    beat(lab, sid, BOOT, 4, 304, 303)
    assert evidence(lab) == "DOWN"
    assert lab.query("SELECT expires_ms FROM ordered_samples")[0][0] <= before[0][0]
    beat(lab, sid, BOOT, 5, 305, 305, sample_id=identity(BOOT, 303))
    assert evidence(lab) == "UNKNOWN" and watermark(lab) == 303
    beat(lab, sid, BOOT, 6, 306, 302)
    assert evidence(lab) == "STALE" and watermark(lab) == 303
    beat(lab, sid, BOOT, 7, 307, 303)
    assert evidence(lab) == "STALE" and lab.active() == {"MAIN_VPN_DOWN"}
    beat(lab, sid, BOOT, 8, 308, 308, status="OK")
    assert lab.active() == {"MAIN_VPN_DOWN"}
    beat(lab, sid, BOOT, 9, 309, 309, status="OK")
    assert not lab.active()
    report("ORD-E2E-01", boundary="real HTTP repeat, relabel, reordering and recovery")
    for seq in range(10, 42):
        beat(lab, sid, BOOT, seq, 300 + seq, 300 + seq, status="OK")
    assert lab.query("SELECT count(*) FROM sample_identities") == [(0,)]
    assert lab.query("SELECT count(*) FROM ordered_samples") == [(1,)]
    assert lab.query("SELECT count(*) FROM ordered_boots") == [(1,)]
    report("ORD-E2E-02", observations=41, sample_rows=1, legacy_rows=0)

    sid = session(lab, SECOND_BOOT)
    beat(lab, sid, SECOND_BOOT, 1, 10, 10, status="OK")
    assert evidence(lab) == "OK" and watermark(lab) == 10
    sid = session(lab, BOOT)
    beat(lab, sid, BOOT, 1, 400, 400, status="OK")
    assert evidence(lab) == "UNKNOWN" and watermark(lab) == 10
    sid = session(lab, SECOND_BOOT)
    beat(lab, sid, SECOND_BOOT, 1, 9, 9, status="OK")
    assert evidence(lab) == "UNKNOWN" and watermark(lab) == 10
    beat(lab, sid, SECOND_BOOT, 2, 11, 11, status="OK")
    assert evidence(lab) == "OK" and watermark(lab) == 11
    report("ORD-E2E-03", boundary="retired boot and cross-session uptime regression rejected")

    lab.kill()
    lab.launch()
    sid = session(lab, SECOND_BOOT)
    beat(lab, sid, SECOND_BOOT, 1, 12, 11, status="OK")
    assert evidence(lab) == "UNKNOWN" and watermark(lab) == 11
    beat(lab, sid, SECOND_BOOT, 2, 13, 13, status="OK")
    assert evidence(lab) == "OK" and watermark(lab) == 13
    report("ORD-E2E-04", boundary="real process restart retains source watermark")

    lab.kill()
    # Offline fixture fills the actual boot-registry cap, not a patched limit.
    with closing(sqlite3.connect(lab.db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executemany(
            "INSERT INTO ordered_boots(gateway_id,boot_id) VALUES (?,?)",
            [(GATEWAY, f"{i:032x}") for i in range(4094)],
        )
    lab.launch()
    sid = session(lab, THIRD_BOOT)
    beat(lab, sid, THIRD_BOOT, 1, 1, 1, status="OK")
    assert evidence(lab) == "UNKNOWN"
    assert lab.query("SELECT state,evidence_saturated FROM reachability") == [("ONLINE", 1)]
    assert lab.query("SELECT count(*) FROM ordered_boots") == [(4096,)]
    sid = session(lab, SECOND_BOOT)
    beat(lab, sid, SECOND_BOOT, 1, 14, 14, status="OK")
    assert evidence(lab) == "OK" and watermark(lab) == 14
    assert lab.query("SELECT count(*) FROM ordered_samples") == [(1,)]
    assert lab.query("PRAGMA integrity_check") == [("ok",)]
    assert lab.query("PRAGMA foreign_key_check") == []
    report("ORD-E2E-05", boot_cap=4096, boundary="saturation preserves authenticated transport")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-ordered-e2e-") as directory:
        lab = Lab(Path(directory))
        try:
            exercise(lab)
        finally:
            lab.kill()
    print("ORDERED_SYSTEM_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
