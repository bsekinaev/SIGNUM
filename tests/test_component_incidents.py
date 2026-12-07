import json
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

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
    engine = database_engine(tmp_path / "components.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        yield engine, store, clock, store.provision(GATEWAY)
    finally:
        engine.dispose()


def wire(**fields: object) -> bytes:
    return json.dumps(dict(schema_version=1, gateway_id=GATEWAY, **fields)).encode()


def beat(
    store: AdmissionStore,
    token: str,
    sid: str,
    seq: int,
    sample: int,
    *,
    main: str = "DOWN",
    torrent: str = "DOWN",
    wan: str = "OK",
    age: int = 0,
    uptime: int | None = None,
    boot: str = BOOT,
) -> bytes:
    challenge = store.challenge(token, wire(session_id=sid, sequence=seq))
    payload = json.loads(FIXTURE.read_bytes())
    payload.update(
        session_id=sid,
        challenge=challenge.challenge,
        sequence=seq,
        boot_id=boot,
        uptime_seconds=300 + sample * 30 if uptime is None else uptime,
    )
    statuses = (("wan", wan), ("main", main), ("torrent", torrent))
    for index, (component, status) in enumerate(statuses):
        observation = {"status": status}
        if status in ("OK", "DOWN", "DEGRADED", "DISABLED"):
            payload["observations"][component] = {
                **observation,
                "sample": {"sample_id": f"{sample * 16 + index:032x}", "age_seconds": age},
            }
        else:
            payload["observations"][component] = observation
    return json.dumps(payload).encode()


def active(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        statement = text("SELECT category FROM incidents WHERE state='OPEN'")
        categories: Sequence[object] = conn.execute(statement).scalars().all()
        return {str(category) for category in categories}


def test_distinct_failures_and_recovery(lab: tuple[Engine, AdmissionStore, Clock, str]) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq, sample in enumerate((1, 1, 2, 3), 1):
        body = beat(store, token, sid, seq, sample)
        assert store.ingest(token, body).status == "ACCEPTED"
        assert store.ingest(token, body).status == "DUPLICATE"
        if seq < 4:
            assert not active(engine)
        clock.now += 20_000
    assert active(engine) == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN", "BOTH_VPN_DOWN"}
    for seq, sample in ((5, 4), (6, 5)):
        store.ingest(token, beat(store, token, sid, seq, sample, main="OK", torrent="OK"))
        if seq == 5:
            assert len(active(engine)) == 3
        clock.now += 20_000
    assert not active(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM incident_events")).scalar_one() == 6
        assert conn.execute(text("SELECT count(*) FROM notification_outbox")).scalar_one() == 8


@pytest.mark.parametrize("uncertain", ["UNKNOWN", "STALE", "DISABLED", "DEGRADED"])
def test_uncertainty_breaks_streak(
    lab: tuple[Engine, AdmissionStore, Clock, str], uncertain: str
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq, status in enumerate(("DOWN", "DOWN", uncertain, "DOWN", "DOWN"), 1):
        store.ingest(token, beat(store, token, sid, seq, seq, main=status, torrent="OK"))
        clock.now += 20_000
    assert "MAIN_VPN_DOWN" not in active(engine)


def test_wan_unknown_prevents_both_vpn_diagnosis(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq in range(1, 4):
        store.ingest(token, beat(store, token, sid, seq, seq, wan="UNKNOWN"))
        clock.now += 20_000
    assert active(engine) == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN"}


def test_unknown_does_not_close_open_episode(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq, status in enumerate(("DOWN", "DOWN", "DOWN", "OK", "UNKNOWN", "OK"), 1):
        store.ingest(token, beat(store, token, sid, seq, seq, main=status, torrent="OK"))
        clock.now += 20_000
    assert active(engine) == {"MAIN_VPN_DOWN"}


def test_out_of_order_sample_breaks_streak(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq, age in enumerate((0, 40, 0), 1):
        store.ingest(token, beat(store, token, sid, seq, seq, age=age))
        if seq == 2:
            snapshot = store.snapshot(GATEWAY)
            assert snapshot is not None
            assert snapshot.components["main"] == "UNKNOWN"
        clock.now += 20_000
    assert not active(engine)


def test_restart_does_not_complete_old_streak(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq in (1, 2):
        store.ingest(token, beat(store, token, sid, seq, seq))
        clock.now += 20_000
    replacement = AdmissionStore.activate(engine, clock)
    sid = replacement.open(token, wire(boot_id=BOOT)).session_id
    replacement.ingest(token, beat(replacement, token, sid, 1, 3))
    assert not active(engine)


def test_component_outbox_failure_rolls_back(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq in (1, 2):
        store.ingest(token, beat(store, token, sid, seq, seq))
        clock.now += 20_000
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER reject_component_outbox BEFORE INSERT ON notification_outbox
            BEGIN SELECT RAISE(ABORT,'synthetic failure'); END
        """)
    body = beat(store, token, sid, 3, 3)
    before = store.last_seen(GATEWAY)
    with pytest.raises(ProtocolError, match="^UNAVAILABLE$"):
        store.ingest(token, body)
    assert not active(engine) and store.last_seen(GATEWAY) == before
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER reject_component_outbox")
    assert store.ingest(token, body).status == "ACCEPTED"
    assert len(active(engine)) == 3


def test_repeated_unordered_wan_never_confirms_both_vpn(
    lab: tuple[Engine, AdmissionStore, Clock, str],
) -> None:
    engine, store, clock, token = lab
    sid = store.open(token, wire(boot_id=BOOT)).session_id
    for seq in range(1, 6):
        body = json.loads(beat(store, token, sid, seq, seq))
        if seq >= 2:
            # WAN checked uptime regresses at seq=2, and then its ID repeats.
            body["observations"]["wan"]["sample"] = {
                "sample_id": "f" * 32,
                "age_seconds": 40 + (seq - 2) * 20,
            }
        store.ingest(token, json.dumps(body).encode())
        clock.now += 20_000
    assert active(engine) == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN"}
