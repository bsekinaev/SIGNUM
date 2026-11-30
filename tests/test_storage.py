import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from signum.protocol.admission import token_digest
from signum.protocol.models import ProtocolError
from signum.storage.engine import database_engine, migrate
from signum.storage.store import AdmissionStore

GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
FIXTURE = Path(__file__).resolve().parents[1] / "contracts/v1/fixtures/valid/heartbeat.json"


class Clock:
    now = 100

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def db(tmp_path: Path) -> Iterator[tuple[Engine, AdmissionStore, Clock]]:
    engine = database_engine(tmp_path / "signum.sqlite3")
    migrate(engine)
    clock = Clock()
    store = AdmissionStore.activate(engine, clock)
    try:
        yield engine, store, clock
    finally:
        engine.dispose()


def wire(**fields: object) -> bytes:
    return json.dumps(dict(schema_version=1, gateway_id=GATEWAY, **fields)).encode()


def session(store: AdmissionStore, token: str) -> str:
    return store.open(token, wire(boot_id=BOOT)).session_id


def beat(store: AdmissionStore, token: str, sid: str, seq: int = 1) -> bytes:
    challenge = store.challenge(token, wire(session_id=sid, sequence=seq))
    payload = json.loads(FIXTURE.read_bytes())
    payload.update(session_id=sid, sequence=seq, challenge=challenge.challenge)
    return json.dumps(payload).encode()


def test_migration_settings_and_persisted_digest(
    db: tuple[Engine, AdmissionStore, Clock],
) -> None:
    engine, store, _ = db
    migrate(engine)
    token = store.provision(GATEWAY)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
        assert conn.exec_driver_sql("PRAGMA synchronous").scalar_one() == 2
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 1000
        row = conn.execute(text("SELECT credential_digest FROM gateways")).one()
        assert row[0] == token_digest(token)
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0001_admission"
        )
    assert store.last_seen(GATEWAY) is None


def test_ack_loss_and_reopen_connection(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    sid = session(store, token)
    body = beat(store, token, sid)
    assert store.last_seen(GATEWAY) is None
    clock.now = 200
    assert store.ingest(token, body).status == "ACCEPTED"
    assert store.last_seen(GATEWAY) == 200
    engine.dispose()
    clock.now = 1000
    assert store.ingest(token, body).status == "DUPLICATE"
    assert store.last_seen(GATEWAY) == 200
    with pytest.raises(ProtocolError, match="^SEQUENCE_CONFLICT$"):
        store.ingest(token, body + b" ")


def test_atomic_rollback(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER deny_last_seen BEFORE UPDATE OF last_seen_ms ON gateways
            BEGIN SELECT RAISE(ABORT, 'injected fault'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    assert store.last_seen(GATEWAY) is None
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER deny_last_seen")
    clock.now = 300
    assert store.ingest(token, body).status == "ACCEPTED"
    assert store.last_seen(GATEWAY) == 300


def test_concurrent_same_challenge(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, _ = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: store.ingest(token, body).status, range(2)))
    assert sorted(results) == ["ACCEPTED", "DUPLICATE"]


def test_busy_database_fails_closed(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, _ = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    with engine.connect() as other:
        other.exec_driver_sql("BEGIN IMMEDIATE")
        with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
            store.ingest(token, body)
        other.rollback()
    assert store.last_seen(GATEWAY) is None
    assert store.ingest(token, body).status == "ACCEPTED"


def test_epoch_fence_and_clock_regression(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    clock.now = 500
    assert store.ingest(token, body).status == "ACCEPTED"
    clock.now = 499
    with pytest.raises(ProtocolError, match="^CLOCK_INVALID$"):
        store.ingest(token, body)
    clock.now = 10
    replacement = AdmissionStore.activate(engine, clock)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        replacement.ingest(token, body)
    assert replacement.last_seen(GATEWAY) is None
    fresh = beat(replacement, token, session(replacement, token))
    assert replacement.ingest(token, fresh).status == "ACCEPTED"


def test_credential_rotation_and_revoke(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, _ = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    rotated = store.rotate(GATEWAY)
    with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
        store.ingest(token, body)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        store.ingest(rotated, body)
    fresh = beat(store, rotated, session(store, rotated))
    assert store.ingest(rotated, fresh).status == "ACCEPTED"
    store.revoke(GATEWAY)
    with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
        store.ingest(rotated, fresh)


def test_scope_and_expired_challenge(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
        store.open("a" * 43, wire(boot_id=BOOT))
    token = store.provision(GATEWAY)
    sid = session(store, token)
    body = beat(store, token, sid)
    clock.now += 10_000
    with pytest.raises(ProtocolError, match="^CHALLENGE_EXPIRED$"):
        store.ingest(token, body)
    assert store.last_seen(GATEWAY) is None
    assert store.ingest(token, beat(store, token, sid)).status == "ACCEPTED"
