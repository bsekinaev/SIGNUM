"""Destructive fault qualification exclusively on temporary synthetic databases."""

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from signum.protocol.models import ProtocolError
from signum.storage.engine import database_engine, migrate
from signum.storage.store import AdmissionStore

GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
FIXTURE = Path(__file__).resolve().parents[1] / "contracts/v1/fixtures/valid/heartbeat.json"


def wire(**fields: object) -> bytes:
    return json.dumps(dict(schema_version=1, gateway_id=GATEWAY, **fields)).encode()


def prepare(store: AdmissionStore, token: str) -> bytes:
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    challenge = store.challenge(token, wire(session_id=sid, sequence=1))
    message = json.loads(FIXTURE.read_bytes())
    message.update(session_id=sid, challenge=challenge.challenge)
    return json.dumps(message).encode()


def test_sqlite_full_rolls_back_admission(tmp_path: Path) -> None:
    path = tmp_path / "full.sqlite3"
    engine = database_engine(path)
    try:
        migrate(engine)
        store = AdmissionStore.activate(engine, clock=lambda: 100)
        token = store.provision(GATEWAY)
        body = prepare(store, token)
        # Force an actual SQLite allocation failure during the ingest transaction.
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE fault_padding(payload BLOB)")
            conn.exec_driver_sql("""
                CREATE TRIGGER fault_full AFTER UPDATE OF last_seen_ms ON gateways
                BEGIN INSERT INTO fault_padding VALUES (zeroblob(1048576)); END
            """)
        with engine.connect() as conn:
            pages = int(conn.exec_driver_sql("PRAGMA page_count").scalar_one())
            conn.exec_driver_sql(f"PRAGMA max_page_count={pages}")
            conn.commit()
        with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
            store.ingest(token, body)
        assert store.last_seen(GATEWAY) is None
        with engine.begin() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM sample_identities").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT last_sequence FROM sessions").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT count(*) FROM fault_padding").scalar_one() == 0
            conn.exec_driver_sql("DROP TRIGGER fault_full")
        assert store.ingest(token, body).status == "ACCEPTED"
    finally:
        engine.dispose()


def test_killed_writer_recovers_uncommitted_transaction(tmp_path: Path) -> None:
    path = tmp_path / "kill.sqlite3"
    marker = tmp_path / "uncommitted"
    engine = database_engine(path)
    try:
        migrate(engine)
        store = AdmissionStore.activate(engine, clock=lambda: 100)
        token = store.provision(GATEWAY)
        body = prepare(store, token)
        # Child holds an uncommitted write lock and changes real admission rows.
        # No credentials are passed to the child process.
        script = """
import sqlite3, sys, time
from pathlib import Path
conn = sqlite3.connect(sys.argv[1])
conn.execute("BEGIN IMMEDIATE")
conn.execute("UPDATE gateways SET last_seen_epoch='fault',last_seen_ms=999")
conn.execute("UPDATE sessions SET challenge_expires_ms=0")
Path(sys.argv[2]).write_text("ready", encoding="utf-8")
time.sleep(60)
"""
        proc = subprocess.Popen([sys.executable, "-c", script, str(path), str(marker)])
        try:
            deadline = time.monotonic() + 15
            while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert marker.exists() and proc.poll() is None
            proc.kill()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        engine.dispose()
        assert store.last_seen(GATEWAY) is None
        assert store.ingest(token, body).status == "ACCEPTED"
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA integrity_check").scalar_one() == "ok"
    finally:
        engine.dispose()


def test_backup_restore_requires_new_epoch_and_credential_reconciliation(tmp_path: Path) -> None:
    path = tmp_path / "original.sqlite3"
    backup = tmp_path / "restored.sqlite3"
    engine = database_engine(path)
    restored_engine = database_engine(backup)
    try:
        migrate(engine)
        store = AdmissionStore.activate(engine, clock=lambda: 100)
        token = store.provision(GATEWAY)
        body = prepare(store, token)
        assert store.ingest(token, body).status == "ACCEPTED"
        with sqlite3.connect(path) as source, sqlite3.connect(backup) as target:
            source.backup(target)
        rotated = store.rotate(GATEWAY)
        # Restore is offline. The backup predates rotation: reconcile before serving.
        restored = AdmissionStore.activate(restored_engine, clock=lambda: 10)
        assert restored.last_seen(GATEWAY) is None
        with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
            restored.ingest(token, body)
        replacement = restored.rotate(GATEWAY)
        for old in (token, rotated):
            with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
                restored.open(old, wire(boot_id=BOOT))
        assert restored.ingest(replacement, prepare(restored, replacement)).status == "ACCEPTED"
    finally:
        engine.dispose()
        restored_engine.dispose()
