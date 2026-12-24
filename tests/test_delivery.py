import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from signum.protocol.admission import token_digest
from signum.protocol.models import ProtocolError
from signum.storage.delivery import LEASE_MS, DeliveryQueue, Lease, Result
from signum.storage.delivery_diagnostics import DeliveryDiagnosticsError, delivery_snapshot
from signum.storage.engine import database_engine, migrate
from signum.storage.hold_release import HoldReleaseError, release_hold
from signum.storage.store import AdmissionStore
from signum.storage.worker import run_once

GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
FIXTURE = Path(__file__).resolve().parents[1] / "contracts/v1/fixtures/valid/heartbeat.json"


class Clock:
    now = 100

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[tuple[Engine, AdmissionStore, Clock, str]]:
    engine = database_engine(tmp_path / "delivery.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        token = store.provision(GATEWAY)
        clock.now += 100_000
        store.watchdog_tick()
        yield engine, store, clock, token
    finally:
        engine.dispose()


def wire(**fields: object) -> bytes:
    return json.dumps(dict(schema_version=1, gateway_id=GATEWAY, **fields)).encode()


def recover(store: AdmissionStore, clock: Clock, token: str) -> None:
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq in (1, 2):
        challenge = store.challenge(token, wire(session_id=sid, sequence=seq))
        payload = json.loads(FIXTURE.read_bytes())
        payload.update(session_id=sid, sequence=seq, challenge=challenge.challenge)
        store.ingest(token, json.dumps(payload).encode())
        clock.now += 30_000


def test_channel_isolation_and_retry_after(lab: tuple[Engine, AdmissionStore, Clock, str]) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)
    telegram = queue.claim("telegram")
    email = queue.claim("email")
    assert telegram is not None and email is not None
    assert queue.claim("telegram") is None
    assert queue.finish(telegram, Result("RETRY", 90_000))
    assert queue.finish(email, Result("ACCEPTED"))
    assert queue.claim("telegram") is None
    clock.now += 89_999
    assert queue.claim("telegram") is None
    clock.now += 1
    again = queue.claim("telegram")
    assert again is not None and again.attempt_no == 2
    assert not queue.finish(telegram, Result("ACCEPTED"))
    assert queue.finish(again, Result("PERM_FAILED"))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM delivery_attempts")).scalar_one() == 3


def test_concurrent_claim(lab: tuple[Engine, AdmissionStore, Clock, str]) -> None:
    _, store, _, _ = lab
    queue = DeliveryQueue(store)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: queue.claim("email"), range(2)))
    assert sum(result is not None for result in results) == 1


def test_expired_lease_is_unknown(lab: tuple[Engine, AdmissionStore, Clock, str]) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)
    first = queue.claim("email")
    assert first is not None
    clock.now += LEASE_MS
    assert not queue.finish(first, Result("ACCEPTED"))
    assert queue.claim("email") is None
    with engine.connect() as conn:
        assert conn.execute(text("SELECT outcome FROM delivery_attempts")).scalar_one() == "UNKNOWN"
    clock.now += 15_000
    second = queue.claim("email")
    assert second is not None and second.token != first.token
    assert not queue.finish(first, Result("ACCEPTED"))
    assert queue.finish(second, Result("ACCEPTED"))


def test_restart_fences_attempt_and_rebases_retry(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)
    first = queue.claim("email")
    telegram = queue.claim("telegram")
    assert first is not None and telegram is not None
    assert queue.finish(telegram, Result("RETRY", 90_000))
    clock.now = 10
    replacement = DeliveryQueue(AdmissionStore.activate(engine, clock))
    assert not replacement.finish(first, Result("ACCEPTED"))
    assert replacement.claim("email") is None
    assert replacement.claim("telegram") is None
    clock.now += 15_000
    second = replacement.claim("email")
    assert second is not None and second.attempt_no == 2
    assert replacement.finish(second, Result("ACCEPTED"))
    assert replacement.claim("telegram") is None
    clock.now += 75_000
    assert replacement.claim("telegram") is not None


def test_recovery_while_inflight_suppresses_obsolete_retry(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    queue = DeliveryQueue(store)
    first = queue.claim("email")
    assert first is not None
    recover(store, clock, token)
    # Exactly at expiry: recovery can be claimed only after resolving old lease.
    assert not queue.finish(first, Result("RETRY"))
    next_lease = queue.claim("email")
    assert next_lease is not None and next_lease.kind == "RECOVERED"
    assert queue.finish(next_lease, Result("ACCEPTED"))
    with engine.connect() as conn:
        states = conn.execute(
            text("SELECT state FROM notification_outbox WHERE channel='email' ORDER BY outbox_id")
        ).all()
    assert states == [("COALESCED",), ("ACCEPTED",)]


def test_provider_exception_and_retry_budget(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)

    class FailingProvider:
        def deliver(self, lease: Lease) -> Result:
            raise RuntimeError("synthetic ambiguous outcome")

    for _ in range(6):
        assert run_once(queue, "email", FailingProvider())
        clock.now += 3_600_000
    assert not run_once(queue, "email", FailingProvider())
    with engine.connect() as conn:
        statement = text("SELECT count(*) FROM delivery_attempts WHERE outcome='UNKNOWN'")
        assert conn.execute(statement).scalar_one() == 6
        item = conn.execute(
            text("SELECT state,due_ms,attempt_count FROM notification_outbox WHERE channel='email'")
        ).one()
    assert item == ("UNKNOWN", None, 6)


def test_revocation_preserves_attempt_history(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, _, _ = lab
    queue = DeliveryQueue(store)
    lease = queue.claim("email")
    assert lease is not None
    store.revoke(GATEWAY)
    assert queue.finish(lease, Result("UNKNOWN"))
    assert queue.claim("email") is None
    assert queue.claim("telegram") is None
    with engine.connect() as conn:
        assert conn.execute(text("SELECT outcome FROM delivery_attempts")).scalar_one() == "UNKNOWN"
        statement = text("SELECT state FROM notification_outbox WHERE channel='email'")
        assert conn.execute(statement).scalar_one() == "COALESCED"


def test_claim_and_settlement_atomic_rollback(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, _, _ = lab
    queue = DeliveryQueue(store)
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER fail_claim BEFORE INSERT ON delivery_attempts
            BEGIN SELECT RAISE(ABORT,'synthetic claim failure'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        queue.claim("email")
    with engine.begin() as conn:
        statement = text(
            "SELECT state,attempt_count FROM notification_outbox WHERE channel='email'"
        )
        assert conn.execute(statement).one() == ("QUEUED", 0)
        assert conn.execute(text("SELECT count(*) FROM delivery_attempts")).scalar_one() == 0
        conn.exec_driver_sql("DROP TRIGGER fail_claim")
    lease = queue.claim("email")
    assert lease is not None
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER fail_finish BEFORE UPDATE ON notification_outbox
            WHEN NEW.state='ACCEPTED' BEGIN SELECT RAISE(ABORT,'synthetic failure'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        queue.finish(lease, Result("ACCEPTED"))
    with engine.begin() as conn:
        outcome: object = conn.execute(text("SELECT outcome FROM delivery_attempts")).scalar_one()
        assert outcome == "INFLIGHT"
        conn.exec_driver_sql("DROP TRIGGER fail_finish")
    assert queue.finish(lease, Result("ACCEPTED"))


def test_migrate_existing_outbox(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "upgrade.sqlite3")
    try:
        migrate(engine, "0004_components")
        with engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO gateways(gateway_id,credential_digest,generation,enabled)
                    VALUES (:gateway,:digest,1,1)
                """),
                {"gateway": GATEWAY, "digest": token_digest("A" * 43)},
            )
            conn.execute(
                text("""
                    INSERT INTO incidents(
                        incident_id,gateway_id,category,episode_id,state,opened_epoch,opened_ms
                    ) VALUES (1,:gateway,'WAN_DOWN','episode','OPEN','old',100)
                """),
                {"gateway": GATEWAY},
            )
            conn.exec_driver_sql("""
                INSERT INTO incident_events(event_id,incident_id,kind,epoch,observed_ms)
                VALUES (7,1,'OPEN','old',100)
            """)
            conn.exec_driver_sql("""
                INSERT INTO notification_outbox(outbox_id,event_id,channel,state,reason)
                VALUES (8,7,'telegram','QUEUED',NULL),
                       (9,7,'email','COALESCED','HISTORICAL')
            """)
        migrate(engine)
        migrate(engine)
        with engine.connect() as conn:
            result = conn.execute(
                text("""
                    SELECT outbox_id,event_id,state,reason,attempt_count
                    FROM notification_outbox ORDER BY outbox_id
                """)
            ).all()
            assert result == [
                (8, 7, "QUEUED", None, 0),
                (9, 7, "COALESCED", "HISTORICAL", 0),
            ]
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()


def test_correlation_migration_preserves_existing_leases(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "correlation-upgrade.sqlite3")
    try:
        migrate(engine, "0007_ordered_samples")
        # Seed the durable 0007 contract, not today's watchdog against an old schema.
        # Distinct states exercise both outbox migration and preservation of a live lease.
        epoch = "old-epoch"
        email = Lease(9, "test-email-lease", "email", GATEWAY, "WAN_DOWN", "ep", "OPEN", 1)
        with engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO admission_epoch VALUES (1,?,100)", (epoch,))
            conn.exec_driver_sql(
                "INSERT INTO gateways(gateway_id,credential_digest,generation,enabled) "
                "VALUES (?,zeroblob(32),1,1)",
                (GATEWAY,),
            )
            conn.exec_driver_sql(
                "INSERT INTO incidents(incident_id,gateway_id,category,episode_id,state,"
                "opened_epoch,opened_ms) VALUES (1,?,'WAN_DOWN','ep','OPEN',?,100)",
                (GATEWAY, epoch),
            )
            conn.exec_driver_sql(
                "INSERT INTO incident_events(event_id,incident_id,kind,epoch,observed_ms) "
                "VALUES (7,1,'OPEN',?,100)",
                (epoch,),
            )
            conn.exec_driver_sql(
                "INSERT INTO notification_outbox(outbox_id,event_id,channel,state,attempt_count,"
                "schedule_epoch,due_ms,delay_ms) VALUES (8,7,'telegram','RETRY',1,?,90100,90000)",
                (epoch,),
            )
            conn.exec_driver_sql(
                "INSERT INTO notification_outbox(outbox_id,event_id,channel,state,attempt_count,"
                "lease_epoch,lease_until_ms,lease_token) VALUES (9,7,'email','INFLIGHT',1,?,?,?)",
                (epoch, 100 + LEASE_MS, email.token),
            )
            conn.exec_driver_sql(
                "INSERT INTO delivery_attempts(outbox_id,attempt_no,lease_token,epoch,started_ms,"
                "finished_epoch,finished_ms,outcome) VALUES (8,1,'test-tg-lease',?,100,?,100,"
                "'RETRY'),(9,1,?,?,100,NULL,NULL,'INFLIGHT')",
                (epoch, epoch, email.token, epoch),
            )
            conn.exec_driver_sql(
                "INSERT INTO delivery_channel_pause(channel,epoch,until_ms,delay_ms) "
                "VALUES ('telegram',?,90100,90000)",
                (epoch,),
            )
        with engine.connect() as conn:
            outbox_sql = "SELECT * FROM notification_outbox ORDER BY outbox_id"
            attempts_sql = "SELECT * FROM delivery_attempts ORDER BY attempt_id"
            outbox = conn.exec_driver_sql(outbox_sql).all()
            attempts = conn.exec_driver_sql(attempts_sql).all()
            pauses = conn.exec_driver_sql("SELECT * FROM delivery_channel_pause").all()
        migrate(engine)
        with engine.connect() as conn:
            assert conn.exec_driver_sql(outbox_sql).all() == outbox
            assert conn.exec_driver_sql(attempts_sql).all() == attempts
            assert conn.exec_driver_sql("SELECT * FROM delivery_channel_pause").all() == pauses
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        queue = DeliveryQueue(AdmissionStore(engine, epoch, Clock()))
        assert queue.finish(email, Result("ACCEPTED"))
    finally:
        engine.dispose()


def test_persisted_delivery_diagnostics(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    database = engine.url.database
    assert database is not None
    path = Path(database)
    queue = DeliveryQueue(store)
    initial = delivery_snapshot(path)
    assert initial["telegram"]["pending"] == 1
    assert initial["email"]["pending"] == 1

    email = queue.claim("email")
    assert email is not None
    assert queue.finish(email, Result("PERM_FAILED"))
    for _ in range(6):
        telegram = queue.claim("telegram")
        assert telegram is not None
        assert queue.finish(telegram, Result("UNKNOWN"))
        clock.now += 3_600_000

    snapshot = delivery_snapshot(path)
    assert snapshot["email"]["permanent_failures"] == 1
    assert snapshot["telegram"]["terminal_unknown"] == 1
    assert snapshot["email"]["open_incident_terminal_failures"] == 1
    assert snapshot["telegram"]["open_incident_terminal_failures"] == 1
    assert snapshot["telegram"]["pending"] == 0
    store.check_epoch()

    recover(store, clock, token)
    recovered = delivery_snapshot(path)
    assert recovered["email"]["permanent_failures"] == 1
    assert recovered["telegram"]["terminal_unknown"] == 1
    assert recovered["email"]["open_incident_terminal_failures"] == 0
    assert recovered["telegram"]["open_incident_terminal_failures"] == 0


def test_persisted_delivery_diagnostics_missing_and_invalid(tmp_path: Path) -> None:
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(DeliveryDiagnosticsError):
        delivery_snapshot(missing)
    assert not missing.exists()
    invalid = tmp_path / "invalid.sqlite3"
    invalid.write_bytes(b"not a database")
    with pytest.raises(DeliveryDiagnosticsError, match="delivery diagnostics unavailable"):
        delivery_snapshot(invalid)
    assert invalid.read_bytes() == b"not a database"


def test_long_retry_channel_pause_and_restart(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)
    lease = queue.claim("telegram")
    email = queue.claim("email")
    assert lease is not None and email is not None
    delay = 86_401_000
    assert queue.finish(lease, Result("RETRY", delay))
    assert queue.finish(email, Result("ACCEPTED"))
    database = engine.url.database
    assert database is not None
    snapshot = delivery_snapshot(Path(database))
    assert snapshot["telegram"]["recorded_pause_delay_ms"] == delay
    assert snapshot["telegram"]["manual_hold"] == 0
    clock.now += 86_400_000
    assert queue.claim("telegram") is None
    clock.now = 10
    replacement = DeliveryQueue(AdmissionStore.activate(engine, clock))
    assert replacement.claim("telegram") is None
    clock.now += delay - 1
    assert replacement.claim("telegram") is None
    clock.now += 1
    again = replacement.claim("telegram")
    assert again is not None and again.attempt_no == 2


def test_overlong_retry_manual_hold_survives_restart(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    queue = DeliveryQueue(store)
    lease = queue.claim("telegram")
    email = queue.claim("email")
    assert lease is not None and email is not None
    assert queue.finish(lease, Result("RETRY", hold=True))
    assert queue.finish(email, Result("ACCEPTED"))
    recover(store, clock, token)
    email_recovery = queue.claim("email")
    assert email_recovery is not None and email_recovery.kind == "RECOVERED"
    assert queue.finish(email_recovery, Result("ACCEPTED"))
    clock.now += 40 * 86_400_000
    assert queue.claim("telegram") is None
    clock.now = 10
    replacement = DeliveryQueue(AdmissionStore.activate(engine, clock))
    assert replacement.claim("telegram") is None
    database = engine.url.database
    assert database is not None
    snapshot = delivery_snapshot(Path(database))
    assert snapshot["telegram"]["manual_hold"] == 1
    assert snapshot["telegram"]["pending"] == 1
    assert snapshot["email"]["accepted"] == 2
    assert snapshot["email"]["manual_hold"] == 0


def test_hold_release_preserves_attempts_and_refuses_finite_pause(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, _ = lab
    queue = DeliveryQueue(store)
    telegram = queue.claim("telegram")
    email = queue.claim("email")
    assert telegram is not None and email is not None
    assert queue.finish(telegram, Result("RETRY", hold=True))
    assert queue.finish(email, Result("RETRY", 90_000))
    with pytest.raises(HoldReleaseError):
        release_hold(engine, "email")
    with engine.connect() as conn:
        original = conn.exec_driver_sql("SELECT * FROM notification_outbox").all()
        attempts = conn.exec_driver_sql("SELECT * FROM delivery_attempts").all()
        epoch = conn.exec_driver_sql("SELECT * FROM admission_epoch").all()
    release_hold(engine, "telegram")
    with pytest.raises(HoldReleaseError):
        release_hold(engine, "telegram")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT * FROM notification_outbox").all() == original
        assert conn.exec_driver_sql("SELECT * FROM delivery_attempts").all() == attempts
        assert conn.exec_driver_sql("SELECT * FROM admission_epoch").all() == epoch
        assert conn.exec_driver_sql(
            "SELECT channel,release_count FROM delivery_hold_release"
        ).all() == [("telegram", 1)]
        assert conn.exec_driver_sql(
            "SELECT channel,delay_ms FROM delivery_channel_pause"
        ).all() == [("email", 90_000)]
    assert queue.claim("telegram") is None
    clock.now += 15_000
    retry = queue.claim("telegram")
    assert retry is not None and retry.attempt_no == 2
    assert queue.claim("email") is None


def test_hold_release_rolls_back_audit_and_hold(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, _, _ = lab
    queue = DeliveryQueue(store)
    lease = queue.claim("telegram")
    assert lease is not None and queue.finish(lease, Result("RETRY", hold=True))
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER fail_release BEFORE DELETE ON delivery_channel_pause
            BEGIN SELECT RAISE(ABORT,'synthetic release failure'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        release_hold(engine, "telegram")
    with engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT channel,until_ms FROM delivery_channel_pause"
        ).all() == [("telegram", None)]
        assert conn.exec_driver_sql("SELECT * FROM delivery_hold_release").all() == []
    assert queue.claim("telegram") is None
