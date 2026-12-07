from pathlib import Path

import pytest
from sqlalchemy import text

from signum.protocol.models import ProtocolError
from signum.storage.engine import database_engine, migrate
from signum.storage.incidents import CATEGORY, record_component, record_reachability
from signum.storage.retention import prune_completed
from signum.storage.store import AdmissionStore, _writer

GATEWAY = "gw_" + "a" * 32


def test_prune_preserves_unresolved_and_rolls_back(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "retention.sqlite3")
    try:
        migrate(engine)
        store = AdmissionStore.activate(engine)
        store.provision(GATEWAY)
        with _writer(engine) as conn:
            now = store._now(conn)
            for _ in range(3):
                record_component(conn, GATEWAY, "MAIN_VPN_DOWN", "OPEN", store.epoch, now)
                record_component(conn, GATEWAY, "MAIN_VPN_DOWN", "RECOVERED", store.epoch, now)
            conn.exec_driver_sql("""
                UPDATE notification_outbox SET state='ACCEPTED'
                WHERE event_id IN (
                    SELECT event_id FROM incident_events WHERE incident_id IN (1,2)
                    AND kind='RECOVERED'
                )
            """)
            conn.exec_driver_sql("""
                UPDATE notification_outbox SET state='PERM_FAILED'
                WHERE event_id IN (
                    SELECT event_id FROM incident_events WHERE incident_id=2 AND kind='RECOVERED'
                )
            """)
            record_component(conn, GATEWAY, "MAIN_VPN_DOWN", "OPEN", store.epoch, now)
            conn.exec_driver_sql("""
                CREATE TRIGGER fail_retention BEFORE INSERT ON retention_totals
                BEGIN SELECT RAISE(ABORT,'synthetic retention failure'); END
            """)
        with pytest.raises(ProtocolError, match="^UNAVAILABLE$"), _writer(engine) as conn:
            prune_completed(conn, GATEWAY, "MAIN_VPN_DOWN", store.epoch, store._now(conn))
        with _writer(engine) as conn:
            assert conn.execute(text("SELECT count(*) FROM incidents")).scalar_one() == 4
            conn.exec_driver_sql("DROP TRIGGER fail_retention")
            removed = prune_completed(
                conn, GATEWAY, "MAIN_VPN_DOWN", store.epoch, store._now(conn)
            )
            assert removed == 1
        with engine.connect() as conn:
            ids = conn.execute(text("SELECT incident_id FROM incidents ORDER BY incident_id")).all()
            assert ids == [(2,), (3,), (4,)]
            total = text("SELECT episodes_removed FROM retention_totals")
            assert conn.execute(total).scalar_one() == 1
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()


def test_reachability_sources_and_attempts_removed_atomically(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "reachability.sqlite3")
    try:
        migrate(engine)
        store = AdmissionStore.activate(engine)
        store.provision(GATEWAY)
        with _writer(engine) as conn:
            now = store._now(conn)
            for kind in ("LOST", "RECOVERED"):
                conn.exec_driver_sql(
                    """
                    INSERT INTO reachability_events(gateway_id,outage_id,kind,epoch,observed_ms)
                    VALUES (?,?,?,?,?)
                    """,
                    (GATEWAY, "a" * 32, kind, store.epoch, now),
                )
                record_reachability(conn, GATEWAY, "a" * 32, kind, store.epoch, now)
            conn.exec_driver_sql("""
                UPDATE notification_outbox SET state='ACCEPTED' WHERE state='QUEUED'
            """)
            conn.exec_driver_sql("""
                INSERT INTO delivery_attempts(
                    outbox_id,attempt_no,lease_token,epoch,started_ms,
                    finished_epoch,finished_ms,outcome
                ) SELECT outbox_id,1,'synthetic-'||outbox_id,'old',1,'old',2,'ACCEPTED'
                FROM notification_outbox WHERE state='ACCEPTED'
            """)
            assert prune_completed(conn, GATEWAY, CATEGORY, store.epoch, now) == 1
            for table in (
                "incidents",
                "incident_events",
                "notification_outbox",
                "delivery_attempts",
                "reachability_events",
            ):
                assert conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() == 0
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()
