import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy import Engine, text

from signum.protocol.admission import token_digest
from signum.protocol.models import ProtocolError
from signum.storage import monitoring
from signum.storage.delivery import DeliveryQueue, Result
from signum.storage.engine import database_engine, migrate
from signum.storage.store import AdmissionStore
from signum.storage.watchdog import run_watchdog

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
            "0012_reachability_pressure"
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


def view(store: AdmissionStore) -> monitoring.Snapshot:
    result = store.snapshot(GATEWAY)
    assert result is not None
    return result


def test_initial_grace_and_two_beat_recovery(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    assert view(store).state == "INIT"
    clock.now = 60_100
    store.watchdog_tick()
    assert view(store).state == "INIT"
    clock.now += 1
    store.watchdog_tick()
    assert view(store).state == "SUSPECT"
    clock.now = 100_100
    store.watchdog_tick()
    lost = view(store)
    assert lost.state == "LOST" and lost.outage_id is not None
    sid = session(store, token)
    first = beat(store, token, sid)
    assert store.ingest(token, first).status == "ACCEPTED"
    assert view(store).state == "RECOVERING"
    assert store.ingest(token, first).status == "DUPLICATE"
    assert view(store).state == "RECOVERING"
    clock.now += 30_000
    assert store.ingest(token, beat(store, token, sid, 2)).status == "ACCEPTED"
    assert view(store).state == "ONLINE" and view(store).outage_id is None
    with engine.connect() as conn:
        events = conn.execute(
            text("SELECT outage_id,kind FROM reachability_events ORDER BY event_id")
        ).all()
    assert events == [(lost.outage_id, "LOST"), (lost.outage_id, "RECOVERED")]


def test_late_heartbeat_cannot_skip_loss(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    token = store.provision(GATEWAY)
    sid = session(store, token)
    first = beat(store, token, sid)
    store.ingest(token, first)
    assert view(store).state == "ONLINE"
    clock.now += 100_000
    second = beat(store, token, sid, 2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        scan = pool.submit(store.watchdog_tick)
        admission = pool.submit(store.ingest, token, second)
        scan.result()
        assert admission.result().status == "ACCEPTED"
    result = view(store)
    assert result.state == "RECOVERING" and result.outage_id is not None


def test_recovery_streak_expires(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    token = store.provision(GATEWAY)
    clock.now += 100_000
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    outage = view(store).outage_id
    clock.now += 60_001
    store.ingest(token, beat(store, token, sid, 2))
    assert view(store).state == "RECOVERING" and view(store).outage_id == outage
    clock.now += 30_000
    store.ingest(token, beat(store, token, sid, 3))
    assert view(store).state == "ONLINE"


def test_restart_preserves_outage_and_gap(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    clock.now += 100_000
    store.watchdog_tick()
    outage = view(store).outage_id
    assert outage is not None
    clock.now = 10
    replacement = AdmissionStore.activate(engine, clock)
    current = view(replacement)
    assert current.state == "INIT" and current.outage_id == outage
    assert current.gap_count == 1 and replacement.last_seen(GATEWAY) is None
    assert set(current.components.values()) == {"UNKNOWN"}
    clock.now += 100_000
    replacement.watchdog_tick()
    assert view(replacement).outage_id == outage
    sid = session(replacement, token)
    replacement.ingest(token, beat(replacement, token, sid))
    assert view(replacement).state == "RECOVERING"
    replacement.ingest(token, beat(replacement, token, sid, 2))
    assert view(replacement).state == "ONLINE"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM reachability_events")).scalar_one() == 2


def test_samples_do_not_extend_expiry(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    assert view(store).components["wan"] == "OK"
    with engine.connect() as conn:
        expiry = int(
            conn.execute(
                text("SELECT expires_ms FROM component_evidence WHERE component='wan'")
            ).scalar_one()
        )
    clock.now += 30_000
    store.ingest(token, beat(store, token, sid, 2))
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT expires_ms FROM component_evidence WHERE component='wan'")
            ).scalar_one()
            == expiry
        )
        assert conn.execute(text("SELECT count(*) FROM sample_identities")).scalar_one() == 5
    clock.now = expiry
    assert view(store).components["wan"] == "STALE"
    assert view(store).components["lan_egress"] == "UNKNOWN"


def test_superseded_sample_and_boot_change(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    token = store.provision(GATEWAY)
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    clock.now += 30_000
    body = json.loads(beat(store, token, sid, 2))
    body["uptime_seconds"] += 30
    body["observations"]["wan"]["sample"]["sample_id"] = "9" * 32
    store.ingest(token, json.dumps(body).encode())
    assert view(store).components["wan"] == "OK"
    clock.now += 30_000
    body = json.loads(beat(store, token, sid, 3))
    body["uptime_seconds"] += 60
    body["observations"]["wan"]["sample"]["age_seconds"] += 60
    store.ingest(token, json.dumps(body).encode())
    assert view(store).components["wan"] == "STALE"
    new_boot = "c" * 32
    sid = store.open(token, wire(boot_id=new_boot)).session_id
    body = json.loads(beat(store, token, sid))
    body["boot_id"] = new_boot
    store.ingest(token, json.dumps(body).encode())
    assert view(store).components["wan"] == "UNKNOWN"


def test_sample_saturation_preserves_transport(
    db: tuple[Engine, AdmissionStore, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, _ = db
    monkeypatch.setattr(monitoring, "MAX_SAMPLE_IDENTITIES", 1)
    token = store.provision(GATEWAY)
    store.ingest(token, beat(store, token, session(store, token)))
    current = view(store)
    assert current.state == "ONLINE" and current.evidence_saturated
    assert current.components["main"] == "UNKNOWN"


def test_monitoring_rollback_includes_receipt(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    engine, store, _ = db
    token = store.provision(GATEWAY)
    body = beat(store, token, session(store, token))
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER deny_evidence BEFORE INSERT ON component_evidence
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    assert view(store).state == "INIT" and store.last_seen(GATEWAY) is None
    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM sample_identities")).scalar_one() == 0
        conn.exec_driver_sql("DROP TRIGGER deny_evidence")
    assert store.ingest(token, body).status == "ACCEPTED"


def test_watchdog_loop_and_revocation(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    store.provision(GATEWAY)
    clock.now += 100_000
    assert run_watchdog(store, Event(), max_ticks=1) == 1
    assert view(store).state == "LOST"
    store.revoke(GATEWAY)
    store.watchdog_tick()
    assert store.snapshot(GATEWAY) is None


def test_upgrade_existing_registry(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "upgrade.sqlite3")
    try:
        migrate(engine, "0001_admission")
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO admission_epoch VALUES (1,'old',100)"))
            conn.execute(
                text("""
                    INSERT INTO gateways(
                        gateway_id,credential_digest,generation,enabled,last_seen_epoch,last_seen_ms
                    ) VALUES (:id,:digest,1,1,'old',100)
                """),
                {"id": GATEWAY, "digest": token_digest("A" * 43)},
            )
        migrate(engine)
        store = AdmissionStore.activate(engine, Clock())
        assert view(store).state == "INIT" and view(store).gap_count == 1
        assert store.last_seen(GATEWAY) is None
    finally:
        engine.dispose()


def test_deferred_recovery_write_failure_does_not_erase_open_outage(
    db: tuple[Engine, AdmissionStore, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, clock = db
    monkeypatch.setattr(monitoring, "MAX_REACHABILITY_EVENTS", 1)
    token = store.provision(GATEWAY)
    clock.now += 100_000
    store.watchdog_tick()
    outage = view(store).outage_id
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    clock.now += 30_000
    body = beat(store, token, sid, 2)
    previous_seen = store.last_seen(GATEWAY)
    # A full history is not a write failure: the 0012 contract defers detail.
    # Fail the actual durable accounting write to exercise the rollback guarantee.
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER reject_missed_detail BEFORE UPDATE OF unrecorded_recoveries
            ON reachability_pressure BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    assert view(store).state == "RECOVERING" and view(store).outage_id == outage
    assert store.last_seen(GATEWAY) == previous_seen
    counters = (
        "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
        "FROM reachability_pressure"
    )
    with engine.begin() as conn:
        assert outage is not None
        assert conn.exec_driver_sql(counters).one() == (1, 0, 0, outage)
        conn.exec_driver_sql("DROP TRIGGER reject_missed_detail")
    assert store.ingest(token, body).status == "ACCEPTED"
    assert store.last_seen(GATEWAY) == clock.now and view(store).state == "ONLINE"
    assert store.ingest(token, body).status == "DUPLICATE"
    assert store.coverage_gap() == "reachability_history_gap"
    with engine.connect() as conn:
        assert conn.exec_driver_sql(counters).one() == (1, 0, 1, None)
        assert conn.exec_driver_sql("SELECT count(*) FROM reachability_events").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT count(*) FROM notification_outbox").scalar_one() == 0


def test_explicit_unknown_and_unverified_lan(db: tuple[Engine, AdmissionStore, Clock]) -> None:
    _, store, clock = db
    token = store.provision(GATEWAY)
    sid = session(store, token)
    first = json.loads(beat(store, token, sid))
    first["observations"]["lan_egress"] = {
        "status": "OK",
        "sample": {"sample_id": "6" * 32, "age_seconds": 1},
    }
    store.ingest(token, json.dumps(first).encode())
    assert view(store).components["lan_egress"] == "UNKNOWN"
    clock.now += 30_000
    second = json.loads(beat(store, token, sid, 2))
    second["observations"]["wan"] = {"status": "UNKNOWN"}
    store.ingest(token, json.dumps(second).encode())
    assert view(store).components["wan"] == "UNKNOWN"
    clock.now += 30_000
    store.ingest(token, beat(store, token, sid, 3))
    assert view(store).components["wan"] == "STALE"


def _fill_reachability(store: AdmissionStore, clock: Clock, token: str) -> None:
    clock.now += 100_000
    store.watchdog_tick()
    assert view(store).state == "LOST"
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    store.ingest(token, beat(store, token, sid, 2))
    assert view(store).state == "ONLINE"


def test_reachability_pressure_keeps_current_state_and_old_intents(
    db: tuple[Engine, AdmissionStore, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, clock = db
    monkeypatch.setattr(monitoring, "MAX_REACHABILITY_EVENTS", 2)
    token = store.provision(GATEWAY)
    _fill_reachability(store, clock, token)
    with engine.connect() as conn:
        original = conn.exec_driver_sql("SELECT * FROM notification_outbox").all()
    clock.now += 100_000
    store.watchdog_tick()
    outage = view(store).outage_id
    assert outage is not None and view(store).state == "LOST"
    assert store.coverage_gap() == "reachability_history_gap"
    clock.now = 10
    replacement = AdmissionStore.activate(engine, clock)
    assert view(replacement).outage_id == outage
    assert replacement.coverage_gap() == "reachability_history_gap"
    sid = session(replacement, token)
    first = beat(replacement, token, sid)
    assert replacement.ingest(token, first).status == "ACCEPTED"
    assert replacement.ingest(token, first).status == "DUPLICATE"
    assert view(replacement).state == "RECOVERING"
    assert replacement.ingest(token, beat(replacement, token, sid, 2)).status == "ACCEPTED"
    assert view(replacement).state == "ONLINE"
    assert replacement.coverage_gap() == "reachability_history_gap"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT * FROM notification_outbox").all() == original
        assert conn.exec_driver_sql(
            "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
            "FROM reachability_pressure"
        ).all() == [(1, 0, 1, None)]
        assert conn.exec_driver_sql("SELECT count(*) FROM reachability_events").scalar_one() == 2


def test_reachability_pressure_promotes_original_outage_after_queue_settlement(
    db: tuple[Engine, AdmissionStore, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, clock = db
    monkeypatch.setattr(monitoring, "MAX_REACHABILITY_EVENTS", 2)
    token = store.provision(GATEWAY)
    _fill_reachability(store, clock, token)
    clock.now += 100_000
    store.watchdog_tick()
    outage = view(store).outage_id
    detected = clock.now
    assert outage is not None
    queue = DeliveryQueue(store)
    for channel in ("telegram", "email"):
        lease = queue.claim(channel)
        assert lease is not None and lease.kind == "RECOVERED"
        assert queue.finish(lease, Result("ACCEPTED"))
    clock.now += 29_999
    store.watchdog_tick()
    assert store.coverage_gap() == "reachability_history_gap"
    clock.now += 1
    store.watchdog_tick()
    assert store.coverage_gap() is None
    with engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT outage_id,kind,epoch,observed_ms FROM reachability_events"
        ).all() == [(outage, "LOST", store.epoch, detected)]
        assert conn.exec_driver_sql(
            "SELECT deferred_opens,promoted_opens,unrecorded_recoveries,outage_id "
            "FROM reachability_pressure"
        ).all() == [(1, 1, 0, None)]
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    store.ingest(token, beat(store, token, sid, 2))
    assert view(store).state == "ONLINE"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM reachability_events").scalar_one() == 2
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []


def test_legacy_full_open_retains_recovery_slot(
    db: tuple[Engine, AdmissionStore, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, clock = db
    token = store.provision(GATEWAY)
    clock.now += 100_000
    store.watchdog_tick()
    outage = view(store).outage_id
    monkeypatch.setattr(monitoring, "MAX_REACHABILITY_EVENTS", 1)
    sid = session(store, token)
    store.ingest(token, beat(store, token, sid))
    store.ingest(token, beat(store, token, sid, 2))
    assert view(store).state == "ONLINE"
    with engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT outage_id,kind FROM reachability_events ORDER BY event_id"
        ).all() == [(outage, "LOST"), (outage, "RECOVERED")]
