"""Actual runtime under a preloaded production-size incident history cap."""

import json
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from system import GATEWAY, Lab, report

CAP = 2048


def seed(lab: Lab) -> None:
    # Offline fixture only: no direct writes while the actual service is running.
    with closing(sqlite3.connect(lab.db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executemany(
            """
            INSERT INTO incidents(
                incident_id,gateway_id,category,episode_id,state,
                opened_epoch,opened_ms,closed_epoch,closed_ms
            ) VALUES (?,?,'MAIN_VPN_DOWN',?,'RECOVERED','fixture',1,'fixture',2)
            """,
            [(i, GATEWAY, f"{i:032x}") for i in range(1, CAP + 1)],
        )
        conn.execute("""
            INSERT INTO incident_events(incident_id,kind,epoch,observed_ms)
            SELECT incident_id,'OPEN','fixture',1 FROM incidents
        """)
        conn.execute("""
            INSERT INTO incident_events(incident_id,kind,epoch,observed_ms)
            SELECT incident_id,'RECOVERED','fixture',2 FROM incidents
        """)
        conn.execute("""
            INSERT INTO notification_outbox(event_id,channel,state,reason)
            SELECT event_id,'telegram',
                CASE WHEN incident_id=1 AND kind='RECOVERED' THEN 'QUEUED' ELSE 'COALESCED' END,
                CASE WHEN incident_id=1 AND kind='RECOVERED' THEN NULL ELSE 'HISTORICAL' END
            FROM incident_events
        """)
        conn.execute("""
            INSERT INTO delivery_attempts(
                outbox_id,attempt_no,lease_token,epoch,started_ms,
                finished_epoch,finished_ms,outcome
            ) SELECT outbox_id,1,'fixture-'||outbox_id,'fixture',1,'fixture',2,'UNKNOWN'
            FROM notification_outbox WHERE outbox_id%2=0 AND state='COALESCED'
        """)
        conn.execute("""
            UPDATE notification_outbox SET attempt_count=1
            WHERE outbox_id IN (SELECT outbox_id FROM delivery_attempts)
        """)


def terminal_pressure(lab: Lab) -> None:
    lab.setup()
    seed(lab)
    with closing(sqlite3.connect(lab.db)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("""
            UPDATE notification_outbox SET
                state=CASE WHEN event_id%2=0 THEN 'PERM_FAILED' ELSE 'UNKNOWN' END,
                reason=NULL
            WHERE event_id IN (
                SELECT event_id FROM incident_events WHERE incident_id>=3 AND kind='RECOVERED'
            )
        """)
        conn.execute("""
            UPDATE notification_outbox SET state='UNKNOWN',reason=NULL,
                schedule_epoch='fixture',due_ms=15000,delay_ms=15000
            WHERE event_id IN (
                SELECT event_id FROM incident_events WHERE incident_id=2 AND kind='RECOVERED'
            )
        """)
    assert lab.query("SELECT count(*) FROM incidents") == [(CAP,)]
    lab.launch()
    sid = lab.session()
    for seq in (1, 2, 3):
        lab.beat(sid, seq, seq)
        time.sleep(1.2)
    assert lab.active() == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN", "BOTH_VPN_DOWN"}
    assert lab.query("SELECT episodes_removed FROM retention_totals") == [(16,)]
    assert lab.query(
        "SELECT permanent_failures,terminal_unknown FROM retention_delivery_totals"
    ) == [(8, 8)]
    assert lab.query(
        "SELECT count(*) FROM incidents WHERE incident_id BETWEEN 3 AND 18"
    ) == [(0,)]
    assert lab.query("""
        SELECT e.incident_id,o.state FROM notification_outbox o
        JOIN incident_events e USING(event_id)
        WHERE e.incident_id IN (1,2) AND e.kind='RECOVERED'
        ORDER BY e.incident_id
    """) == [(1, "QUEUED"), (2, "UNKNOWN")]
    assert lab.query("PRAGMA foreign_key_check") == []
    assert lab.query("PRAGMA integrity_check") == [("ok",)]
    diagnostic = json.loads(lab.cli("delivery-status", str(lab.db)))["channels"]["telegram"]
    assert diagnostic["compacted_permanent_failures"] == 8
    assert diagnostic["compacted_terminal_unknown"] == 8
    report("RET-E2E-03", initial=CAP, pruned=16, preserved_pending=True)
    lab.kill()
    lab.launch()
    assert lab.query(
        "SELECT permanent_failures,terminal_unknown FROM retention_delivery_totals"
    ) == [(8, 8)]
    assert len(lab.active()) == 3
    assert lab.request("/health/ready")[0] == 200
    report("RET-E2E-04", boundary="real restart preserves terminal failure accounting")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-retention-e2e-") as directory:
        lab = Lab(Path(directory))
        try:
            lab.setup()
            seed(lab)
            assert lab.query("SELECT count(*) FROM incidents") == [(CAP,)]
            lab.launch()
            sid = lab.session()
            for seq in (1, 2, 3):
                lab.beat(sid, seq, seq)
                time.sleep(1.2)
            assert lab.active() == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN", "BOTH_VPN_DOWN"}
            assert lab.query("SELECT episodes_removed FROM retention_totals") == [(16,)]
            count = lab.query("SELECT count(*) FROM incidents WHERE category='MAIN_VPN_DOWN'")
            assert count == [(CAP - 16 + 1,)]
            assert lab.query("SELECT state FROM incidents WHERE incident_id=1") == [("RECOVERED",)]
            assert lab.query("""
                SELECT o.state FROM notification_outbox o JOIN incident_events e USING(event_id)
                WHERE e.incident_id=1 AND e.kind='RECOVERED'
            """) == [("QUEUED",)]
            removed = lab.query("SELECT count(*) FROM incidents WHERE incident_id BETWEEN 2 AND 17")
            assert removed == [(0,)]
            assert lab.query("""
                SELECT count(*) FROM delivery_attempts
                WHERE outbox_id NOT IN (SELECT outbox_id FROM notification_outbox)
            """) == [(0,)]
            assert lab.query("PRAGMA integrity_check") == [("ok",)]
            assert lab.query("PRAGMA foreign_key_check") == []
            report("RET-E2E-01", initial=CAP, pruned=16, preserved_pending=True)
            lab.kill()
            lab.launch()
            assert lab.query("SELECT episodes_removed FROM retention_totals") == [(16,)]
            assert len(lab.active()) == 3
            report("RET-E2E-02", boundary="real restart preserves compaction and active episodes")
        finally:
            lab.kill()
    with tempfile.TemporaryDirectory(prefix="signum-terminal-retention-e2e-") as directory:
        lab = Lab(Path(directory))
        try:
            terminal_pressure(lab)
        finally:
            lab.kill()
    print("RETENTION_SYSTEM_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
