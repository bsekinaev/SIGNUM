"""Reachability and sample transitions executed inside the admission writer lock."""

import secrets
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Connection

from signum.protocol.admission import Receipt
from signum.protocol.models import Heartbeat, KnownObservation, Observations, ProtocolError
from signum.storage.components import observe, reset_streaks
from signum.storage.incidents import CATEGORY, record_reachability
from signum.storage.ordered_samples import record_ordered
from signum.storage.retention import prune_completed
from signum.storage.sql import execute, row

SUSPECT_AFTER_MS = 60_000
LOST_AFTER_MS = 100_000
MAX_GATEWAYS = 64
MAX_SAMPLE_IDENTITIES = 300_000
MAX_REACHABILITY_EVENTS = 4096


@dataclass(frozen=True)
class Snapshot:
    state: str
    outage_id: str | None
    gap_count: int
    evidence_saturated: bool
    components: dict[str, str]


def initialize_gateway(conn: Connection, gateway_id: str, epoch: str, now: int) -> None:
    execute(
        conn,
        """
        INSERT INTO reachability(gateway_id,epoch,expected_since_ms,state)
        VALUES (:id,:epoch,:now,'INIT')
        """,
        id=gateway_id,
        epoch=epoch,
        now=now,
    )


def reset_epoch(conn: Connection, epoch: str, now: int, previous_epoch: str | None) -> None:
    count = row(conn, "SELECT count(*) AS n FROM gateways")
    if count is None or int(count["n"]) > MAX_GATEWAYS:
        raise ProtocolError("UNAVAILABLE")
    execute(
        conn,
        """
        INSERT INTO reachability(gateway_id,epoch,expected_since_ms,state,gap_count,previous_epoch)
        SELECT gateway_id,:epoch,:now,'INIT',:gaps,:previous FROM gateways WHERE 1
        ON CONFLICT(gateway_id) DO UPDATE SET
            previous_epoch=reachability.epoch,
            epoch=excluded.epoch,expected_since_ms=excluded.expected_since_ms,state='INIT',
            boot_id=NULL,recovery_count=0,gap_count=reachability.gap_count+1
        """,
        epoch=epoch,
        now=now,
        gaps=int(previous_epoch is not None),
        previous=previous_epoch,
    )
    # Do not reinterpret deadlines from a previous process epoch.
    execute(conn, "DELETE FROM component_evidence")
    reset_streaks(conn)


def _event(
    conn: Connection, gateway_id: str, outage_id: str, kind: str, epoch: str, now: int
) -> None:
    count = row(
        conn,
        "SELECT count(*) AS n FROM reachability_events WHERE gateway_id=:id",
        id=gateway_id,
    )
    if count is None:
        raise ProtocolError("UNAVAILABLE")
    if int(count["n"]) >= MAX_REACHABILITY_EVENTS:
        prune_completed(conn, gateway_id, CATEGORY, epoch, now)
        remaining = row(
            conn,
            "SELECT count(*) AS n FROM reachability_events WHERE gateway_id=:id",
            id=gateway_id,
        )
        if remaining is None or int(remaining["n"]) >= MAX_REACHABILITY_EVENTS:
            # Never silently discard an unconsumed reachability transition.
            raise ProtocolError("UNAVAILABLE")
    execute(
        conn,
        """
        INSERT INTO reachability_events(gateway_id,outage_id,kind,epoch,observed_ms)
        VALUES (:id,:outage,:kind,:epoch,:now)
        """,
        id=gateway_id,
        outage=outage_id,
        kind=kind,
        epoch=epoch,
        now=now,
    )
    record_reachability(conn, gateway_id, outage_id, kind, epoch, now)


def evaluate_deadline(conn: Connection, gateway_id: str, epoch: str, now: int) -> None:
    current = row(
        conn,
        """
        SELECT r.*,g.last_seen_epoch,g.last_seen_ms
        FROM reachability r JOIN gateways g USING(gateway_id)
        WHERE r.gateway_id=:id AND g.enabled=1
        """,
        id=gateway_id,
    )
    if current is None or current["epoch"] != epoch:
        raise ProtocolError("UNAVAILABLE")
    base = (
        int(current["last_seen_ms"])
        if current["last_seen_epoch"] == epoch
        else int(current["expected_since_ms"])
    )
    elapsed = now - base
    if elapsed < 0:
        raise ProtocolError("CLOCK_INVALID")
    state = current["state"]
    outage = current["outage_id"]
    if elapsed >= LOST_AFTER_MS:
        reset_streaks(conn, gateway_id)
        if outage is None:
            outage = secrets.token_hex(16)
            _event(conn, gateway_id, outage, "LOST", epoch, now)
        execute(
            conn,
            """
            UPDATE reachability SET state='LOST',outage_id=:outage,recovery_count=0
            WHERE gateway_id=:id
            """,
            id=gateway_id,
            outage=outage,
        )
    elif elapsed > SUSPECT_AFTER_MS:
        reset_streaks(conn, gateway_id)
        if state == "RECOVERING":
            # The previous episode is still open; a slow recovery streak expires.
            execute(
                conn,
                "UPDATE reachability SET state='LOST',recovery_count=0 WHERE gateway_id=:id",
                id=gateway_id,
            )
        elif state in ("ONLINE", "INIT"):
            execute(
                conn,
                "UPDATE reachability SET state='SUSPECT' WHERE gateway_id=:id",
                id=gateway_id,
            )


def _set_component(
    conn: Connection,
    gateway_id: str,
    component: str,
    status: str,
    sample_id: str | None = None,
    expires_ms: int | None = None,
) -> None:
    execute(
        conn,
        """
        INSERT INTO component_evidence(gateway_id,component,status,sample_id,expires_ms)
        VALUES (:id,:component,:status,:sample,:expires)
        ON CONFLICT(gateway_id,component) DO UPDATE SET
            status=excluded.status,sample_id=excluded.sample_id,expires_ms=excluded.expires_ms
        """,
        id=gateway_id,
        component=component,
        status=status,
        sample=sample_id,
        expires=expires_ms,
    )


def _record_samples(
    conn: Connection, message: Heartbeat, receipt: Receipt, epoch: str, now: int
) -> set[str]:
    newly_recorded: set[str] = set()
    gateway = message.gateway_id
    fresh = {sample.component: sample for sample in receipt.samples}
    for component in Observations.model_fields:
        observation = getattr(message.observations, component)
        if component == "lan_egress":
            # No independent LAN evidence adapter exists yet.
            _set_component(conn, gateway, component, "UNKNOWN")
            continue
        if not isinstance(observation, KnownObservation):
            _set_component(conn, gateway, component, observation.status)
            continue
        identity = observation.sample.sample_id
        sample = fresh.get(component)
        expiry = sample.expires_ms if sample is not None else now
        prior = row(
            conn,
            """
            SELECT * FROM sample_identities WHERE gateway_id=:id
            AND component=:component AND sample_id=:sample
            """,
            id=gateway,
            component=component,
            sample=identity,
        )
        if prior is not None:
            current = row(
                conn,
                """
                SELECT * FROM component_evidence WHERE gateway_id=:id AND component=:component
                """,
                id=gateway,
                component=component,
            )
            same = (
                prior["epoch"] == epoch
                and prior["boot_id"] == message.boot_id
                and prior["status"] == observation.status
            )
            if not same:
                _set_component(conn, gateway, component, "UNKNOWN")
                continue
            expiry = min(expiry, int(prior["expires_ms"]))
            execute(
                conn,
                """
                UPDATE sample_identities SET expires_ms=:expires WHERE gateway_id=:id
                AND component=:component AND sample_id=:sample
                """,
                expires=expiry,
                id=gateway,
                component=component,
                sample=identity,
            )
            if (
                current is None
                or current["sample_id"] != identity
                or current["status"] != observation.status
            ):
                # Old/superseded evidence must never resurrect a current healthy state.
                _set_component(conn, gateway, component, "STALE")
                continue
            expiry = min(expiry, int(current["expires_ms"]))
        else:
            count = row(
                conn, "SELECT sample_count FROM reachability WHERE gateway_id=:id", id=gateway
            )
            if count is None:
                raise ProtocolError("UNAVAILABLE")
            if int(count["sample_count"]) >= MAX_SAMPLE_IDENTITIES:
                execute(
                    conn,
                    "UPDATE reachability SET evidence_saturated=1 WHERE gateway_id=:id",
                    id=gateway,
                )
                _set_component(conn, gateway, component, "UNKNOWN")
                continue
            execute(
                conn,
                """
                INSERT INTO sample_identities(
                    gateway_id,component,sample_id,boot_id,epoch,status,expires_ms
                ) VALUES (:id,:component,:sample,:boot,:epoch,:status,:expires)
                """,
                id=gateway,
                component=component,
                sample=identity,
                boot=message.boot_id,
                epoch=epoch,
                status=observation.status,
                expires=expiry,
            )
            execute(
                conn,
                "UPDATE reachability SET sample_count=sample_count+1 WHERE gateway_id=:id",
                id=gateway,
            )
            if expiry > now:
                newly_recorded.add(component)
        status = observation.status if expiry > now else "STALE"
        _set_component(conn, gateway, component, status, identity, expiry)
    return newly_recorded


def on_heartbeat(
    conn: Connection, message: Heartbeat, receipt: Receipt, epoch: str, now: int
) -> None:
    if not receipt.accepted:
        raise RuntimeError("monitoring requires an accepted receipt")
    gateway = message.gateway_id
    # Evaluate OLD last_seen before recording the new beat, even if a tick was late.
    evaluate_deadline(conn, gateway, epoch, now)
    current = row(conn, "SELECT * FROM reachability WHERE gateway_id=:id", id=gateway)
    if current is None:
        raise ProtocolError("UNAVAILABLE")
    if current["boot_id"] != message.boot_id:
        execute(conn, "DELETE FROM component_evidence WHERE gateway_id=:id", id=gateway)
        reset_streaks(conn, gateway)
    outage = current["outage_id"]
    count = 0
    state = "ONLINE"
    if outage is not None:
        if current["state"] == "RECOVERING" and current["recovery_count"] == 1:
            _event(conn, gateway, str(outage), "RECOVERED", epoch, now)
            outage = None
        else:
            state = "RECOVERING"
            count = 1
    execute(
        conn,
        """
        UPDATE reachability SET state=:state,boot_id=:boot,outage_id=:outage,
        recovery_count=:count WHERE gateway_id=:id
        """,
        state=state,
        boot=message.boot_id,
        outage=outage,
        count=count,
        id=gateway,
    )
    if row(conn, "SELECT gateway_id FROM ordered_gateways WHERE gateway_id=:id", id=gateway):
        newly_recorded = record_ordered(conn, message, receipt, epoch, now)
    else:
        newly_recorded = _record_samples(conn, message, receipt, epoch, now)
    observe(conn, message, newly_recorded, epoch, now)


def tick(conn: Connection, epoch: str, now: int) -> None:
    ids: Sequence[object] = (
        conn.exec_driver_sql("SELECT gateway_id FROM gateways WHERE enabled=1").scalars().all()
    )
    if len(ids) > MAX_GATEWAYS:
        raise ProtocolError("UNAVAILABLE")
    for gateway in ids:
        evaluate_deadline(conn, str(gateway), epoch, now)
    execute(conn, "DELETE FROM component_streaks WHERE expires_ms <= :now", now=now)
    execute(
        conn,
        """
        UPDATE component_evidence SET status='STALE'
        WHERE expires_ms <= :now AND status IN ('OK','DOWN','DEGRADED','DISABLED')
        """,
        now=now,
    )


def snapshot(conn: Connection, gateway_id: str, epoch: str, now: int) -> Snapshot | None:
    current = row(
        conn,
        """
        SELECT r.* FROM reachability r JOIN gateways g USING(gateway_id)
        WHERE r.gateway_id=:id AND g.enabled=1
        """,
        id=gateway_id,
    )
    if current is None:
        return None
    if current["epoch"] != epoch:
        raise ProtocolError("UNAVAILABLE")
    components = dict.fromkeys(Observations.model_fields, "UNKNOWN")
    rows = conn.exec_driver_sql(
        """
        SELECT component,status,expires_ms FROM component_evidence WHERE gateway_id=?
        """,
        (gateway_id,),
    ).mappings()
    for evidence in rows:
        status = str(evidence["status"])
        expiry = evidence["expires_ms"]
        if expiry is not None and int(expiry) <= now:
            status = "STALE"
        components[str(evidence["component"])] = status
    return Snapshot(
        state=str(current["state"]),
        outage_id=str(current["outage_id"]) if current["outage_id"] is not None else None,
        gap_count=int(current["gap_count"]),
        evidence_saturated=bool(current["evidence_saturated"]),
        components=components,
    )
