"""Real watchdog and receipt qualification at the full critical history cap."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from system import GATEWAY, Lab, report

CAP = 4096


def seed(lab: Lab) -> None:
    with closing(sqlite3.connect(lab.db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executemany(
            """
            INSERT INTO reachability_events(gateway_id,outage_id,kind,epoch,observed_ms)
            VALUES (?,?,?,'fixture',?)
            """,
            [
                (GATEWAY, f"{i:032x}", kind, observed)
                for i in range(1, CAP // 2 + 1)
                for kind, observed in (("LOST", 1), ("RECOVERED", 2))
            ],
        )
        conn.execute("""
            INSERT INTO incidents(
                gateway_id,category,episode_id,state,opened_epoch,opened_ms,closed_epoch,closed_ms
            )
            SELECT gateway_id,'REACHABILITY_LOST',outage_id,'RECOVERED','fixture',1,'fixture',2
            FROM reachability_events WHERE kind='LOST'
        """)
        conn.execute("""
            INSERT INTO incident_events(incident_id,kind,epoch,observed_ms,source_event_id)
            SELECT i.incident_id,CASE WHEN r.kind='LOST' THEN 'OPEN' ELSE 'RECOVERED' END,
                r.epoch,r.observed_ms,r.event_id
            FROM reachability_events r JOIN incidents i
                ON r.gateway_id=i.gateway_id AND r.outage_id=i.episode_id
            ORDER BY r.event_id
        """)
        conn.execute("""
            INSERT INTO notification_outbox(event_id,channel,state,reason)
            SELECT e.event_id,c.channel,
                CASE WHEN e.kind='OPEN' THEN 'COALESCED' ELSE 'QUEUED' END,
                CASE WHEN e.kind='OPEN' THEN 'HISTORICAL' ELSE NULL END
            FROM incident_events e CROSS JOIN
                (SELECT 'telegram' AS channel UNION ALL SELECT 'email') c
        """)


def recover(lab: Lab) -> None:
    sid = lab.session()
    first = lab.beat(sid, 1, None)
    assert lab.query("SELECT state FROM reachability") == [("RECOVERING",)]
    assert lab.request("/api/v1/heartbeat", first)[1]["status"] == "DUPLICATE"
    assert lab.query("SELECT state FROM reachability") == [("RECOVERING",)]
    time.sleep(1.2)
    lab.beat(sid, 2, None)
    assert lab.query("SELECT state,outage_id FROM reachability") == [("ONLINE", None)]


def assert_observation(expected: str) -> None:
    result = subprocess.run(
        [sys.executable, "-I", str(Path(__file__).with_name("coverage_observer.py"))],
        env={},
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert json.loads(result.stdout) == {"state": expected}


def run(lab: Lab, restored: Lab) -> None:
    lab.setup()
    seed(lab)
    original = lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id")
    assert len(original) == CAP * 2
    lab.launch()
    assert lab.request("/health/coverage")[0] == 200
    assert_observation("NO_RECORDED_GAP")
    report("META-E2E-01", boundary="independent loopback observer sees no recorded gap")
    lab.beat(lab.session(), 1, None)
    seen = lab.query("SELECT last_seen_ms FROM gateways")[0][0]
    lab.wait_state("LOST", 110)
    outage = lab.query("SELECT outage_id FROM reachability")[0][0]
    detected = lab.query("SELECT opened_epoch,opened_ms FROM reachability_pressure")[0]
    assert 100_000 <= detected[1] - seen <= 105_000
    assert lab.query("SELECT count(*) FROM reachability_events") == [(CAP,)]
    assert lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id") == original
    assert lab.query(
        "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
        "FROM reachability_pressure"
    ) == [(1, 0, 0, outage)]
    assert lab.request("/health/ready")[0] == 200
    assert lab.request("/health/coverage") == (
        503,
        {"status": "not_ready", "reason": "reachability_history_gap"},
    )
    assert_observation("COVERAGE_GAP")
    report("META-E2E-02", boundary="ready 200 with coverage 503 is not a service outage")
    status = json.loads(lab.cli("pressure-status", str(lab.db)))
    reach = next(item for item in status["categories"] if item["category"] == "REACHABILITY_LOST")
    assert reach["active_deferred_outage"] == 1 and reach["at_capacity"] == 1
    assert reach["deferred_outages"] == 1
    report("RET-E2E-07", initial=CAP, detection_ms=detected[1] - seen, preserved_pending=True)

    lab.kill()
    assert_observation("CONNECTION_REFUSED")
    report("META-E2E-03", boundary="independent observer detects refused connection")
    assert lab.cli("backup-db", str(lab.db), str(restored.db)) == "BACKUP_VERIFIED"
    lab.launch()
    assert_observation("COVERAGE_GAP")
    assert lab.query("SELECT outage_id FROM reachability") == [(outage,)]
    recover(lab)
    assert lab.query(
        "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
        "FROM reachability_pressure"
    ) == [(1, 0, 1, None)]
    assert lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id") == original
    assert lab.request("/health/ready")[0] == 200
    assert lab.request("/health/coverage")[0] == 503
    assert_observation("COVERAGE_GAP")
    report("META-E2E-04", boundary="service recovery does not erase historical coverage gap")
    assert lab.query("PRAGMA foreign_key_check") == []
    report("RET-E2E-08", boundary="real restart and two fresh beats, missed detail remains visible")
    lab.kill()

    # Separate isolated rehearsal from the same verified snapshot, never a live restore.
    restored.token = lab.token
    restored.start_time = lab.start_time
    restored.cli("init-db", str(restored.db))
    with closing(sqlite3.connect(restored.db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        # Synthetic capacity relief only; no claim of provider receipt.
        conn.execute("""
            UPDATE notification_outbox SET state='ACCEPTED'
            WHERE event_id IN (
                SELECT event_id FROM incident_events WHERE incident_id=1 AND kind='RECOVERED'
            )
        """)
    restored.launch()
    assert restored.query("SELECT outage_id FROM reachability") == [(outage,)]
    assert restored.query(
        "SELECT outage_id,epoch,observed_ms FROM reachability_events "
        "WHERE epoch!='fixture' AND kind='LOST'"
    ) == [(outage, *detected)]
    assert restored.active() == {"REACHABILITY_LOST"}
    assert restored.query(
        "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
        "FROM reachability_pressure"
    ) == [(1, 1, 0, None)]
    assert restored.request("/health/coverage")[0] == 200
    assert_observation("NO_RECORDED_GAP")
    report("META-E2E-05", boundary="isolated promotion resolves active marker, not delivery")
    recover(restored)
    assert restored.query("SELECT count(*) FROM reachability_events") == [(CAP,)]
    assert restored.query("PRAGMA integrity_check") == [("ok",)]
    assert restored.query("PRAGMA foreign_key_check") == []
    assert lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id") == original
    report("RET-E2E-09", boundary="restored outage promoted with original identity and time")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-reachability-pressure-e2e-") as directory:
        path = Path(directory)
        target = path / "restore"
        target.mkdir(mode=0o700)
        lab, restored = Lab(path), Lab(target)
        try:
            run(lab, restored)
        finally:
            lab.kill()
            restored.kill()
    print("REACHABILITY_PRESSURE_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
