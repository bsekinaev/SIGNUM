import json
from collections.abc import Iterator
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
def lab(tmp_path: Path) -> Iterator[tuple[Engine, AdmissionStore, Clock, str]]:
    engine = database_engine(tmp_path / "incidents.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        yield engine, store, clock, store.provision(GATEWAY)
    finally:
        engine.dispose()


def wire(**fields: object) -> bytes:
    return json.dumps(dict(schema_version=1, gateway_id=GATEWAY, **fields)).encode()


def beat(store: AdmissionStore, token: str, sid: str, seq: int) -> bytes:
    challenge = store.challenge(token, wire(session_id=sid, sequence=seq))
    body = json.loads(FIXTURE.read_bytes())
    body.update(session_id=sid, challenge=challenge.challenge, sequence=seq)
    return json.dumps(body).encode()


def test_episode_and_parallel_delivery_intents(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    clock.now += 100_000
    store.watchdog_tick()
    store.watchdog_tick()
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    first = beat(store, token, sid, 1)
    assert store.ingest(token, first).status == "ACCEPTED"
    assert store.ingest(token, first).status == "DUPLICATE"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM incidents")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM incident_events")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM notification_outbox")).scalar_one() == 2
    clock.now += 30_000
    assert store.ingest(token, beat(store, token, sid, 2)).status == "ACCEPTED"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT state FROM incidents")).scalar_one() == "RECOVERED"
        result = conn.execute(
            text("""
                SELECT e.kind,o.channel,o.state,o.reason FROM notification_outbox o
                JOIN incident_events e USING(event_id) ORDER BY e.event_id,o.channel
            """)
        ).all()
    assert result == [
        ("OPEN", "email", "COALESCED", "OBSOLETE_OPEN"),
        ("OPEN", "telegram", "COALESCED", "OBSOLETE_OPEN"),
        ("RECOVERED", "email", "QUEUED", None),
        ("RECOVERED", "telegram", "QUEUED", None),
    ]


def test_outbox_failure_rolls_back_heartbeat_and_loss(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    clock.now += 100_000
    body = beat(store, token, sid, 1)
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER reject_email BEFORE INSERT ON notification_outbox
            WHEN NEW.channel='email' BEGIN SELECT RAISE(ABORT,'synthetic fault'); END
        """)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    assert store.last_seen(GATEWAY) is None
    with engine.begin() as conn:
        for table in ("incidents", "incident_events", "notification_outbox", "reachability_events"):
            assert conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() == 0
        conn.exec_driver_sql("DROP TRIGGER reject_email")
    assert store.ingest(token, body).status == "ACCEPTED"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM notification_outbox")).scalar_one() == 2


def test_restart_preserves_episode(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    clock.now += 100_000
    store.watchdog_tick()
    clock.now = 10
    replacement = AdmissionStore.activate(engine, clock)
    sid = replacement.open(token, wire(boot_id=BOOT)).session_id
    replacement.ingest(token, beat(replacement, token, sid, 1))
    clock.now += 30_000
    replacement.ingest(token, beat(replacement, token, sid, 2))
    with engine.connect() as conn:
        result = conn.execute(text("SELECT state,opened_epoch,closed_epoch FROM incidents")).one()
        assert result == ("RECOVERED", store.epoch, replacement.epoch)
        assert conn.execute(text("SELECT count(*) FROM incident_events")).scalar_one() == 2


def test_revoke_does_not_invent_recovery(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, _ = lab
    clock.now += 100_000
    store.watchdog_tick()
    store.revoke(GATEWAY)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT state FROM incidents")).scalar_one() == "OPEN"
        result = conn.execute(text("SELECT state,reason FROM notification_outbox")).all()
    assert result == [("COALESCED", "DISABLED_GATEWAY")] * 2


def test_migration_historical_episodes(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "migration.sqlite3")
    try:
        migrate(engine, "0002_monitoring")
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
                    INSERT INTO reachability_events(gateway_id,outage_id,kind,epoch,observed_ms)
                    VALUES (:gateway,:episode,:kind,'previous',:now)
                """),
                [
                    {"gateway": GATEWAY, "episode": "old", "kind": "LOST", "now": 1},
                    {"gateway": GATEWAY, "episode": "old", "kind": "RECOVERED", "now": 2},
                    {"gateway": GATEWAY, "episode": "active", "kind": "LOST", "now": 3},
                ],
            )
        migrate(engine)
        migrate(engine)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM incidents")).scalar_one() == 2
            assert (
                conn.execute(
                    text("SELECT count(*) FROM notification_outbox WHERE state='COALESCED'")
                ).scalar_one()
                == 4
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM notification_outbox WHERE state='QUEUED'")
                ).scalar_one()
                == 2
            )
    finally:
        engine.dispose()
