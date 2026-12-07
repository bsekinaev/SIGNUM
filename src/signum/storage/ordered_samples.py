"""Bounded observation admission for explicitly provisioned ordered-v1 gateways."""

from sqlalchemy import Connection

from signum.protocol.admission import Receipt
from signum.protocol.models import Heartbeat, KnownObservation, Observations, ProtocolError
from signum.protocol.ordered import sample_identity
from signum.storage.sql import execute, row

MAX_BOOTS = 4096


def _set(
    conn: Connection,
    gateway: str,
    component: str,
    status: str,
    identity: str | None = None,
    expiry: int | None = None,
) -> None:
    execute(
        conn,
        """
        INSERT INTO component_evidence(gateway_id,component,status,sample_id,expires_ms)
        VALUES (:id,:component,:status,:sample,:expiry)
        ON CONFLICT(gateway_id,component) DO UPDATE SET
            status=excluded.status,sample_id=excluded.sample_id,expires_ms=excluded.expires_ms
        """,
        id=gateway,
        component=component,
        status=status,
        sample=identity,
        expiry=expiry,
    )


def _boot(conn: Connection, message: Heartbeat) -> bool:
    gateway = message.gateway_id
    current = row(conn, "SELECT * FROM ordered_gateways WHERE gateway_id=:id", id=gateway)
    if current is None:
        raise ProtocolError("UNAVAILABLE")
    if current["boot_id"] == message.boot_id:
        if message.uptime_seconds < int(current["last_uptime"]):
            return False
    else:
        if row(
            conn,
            "SELECT boot_id FROM ordered_boots WHERE gateway_id=:id AND boot_id=:boot",
            id=gateway,
            boot=message.boot_id,
        ):
            # A previously retired boot cannot be reactivated by a fresh session.
            return False
        count = row(
            conn, "SELECT count(*) AS n FROM ordered_boots WHERE gateway_id=:id", id=gateway
        )
        if count is None:
            raise ProtocolError("UNAVAILABLE")
        if int(count["n"]) >= MAX_BOOTS:
            execute(
                conn,
                "UPDATE reachability SET evidence_saturated=1 WHERE gateway_id=:id",
                id=gateway,
            )
            return False
        execute(
            conn,
            "INSERT INTO ordered_boots(gateway_id,boot_id) VALUES (:id,:boot)",
            id=gateway,
            boot=message.boot_id,
        )
        execute(conn, "DELETE FROM ordered_samples WHERE gateway_id=:id", id=gateway)
        execute(conn, "DELETE FROM component_watermarks WHERE gateway_id=:id", id=gateway)
    execute(
        conn,
        "UPDATE ordered_gateways SET boot_id=:boot,last_uptime=:uptime WHERE gateway_id=:id",
        id=gateway,
        boot=message.boot_id,
        uptime=message.uptime_seconds,
    )
    return True


def record_ordered(
    conn: Connection, message: Heartbeat, receipt: Receipt, epoch: str, now: int
) -> set[str]:
    gateway = message.gateway_id
    if not _boot(conn, message):
        for component in Observations.model_fields:
            _set(conn, gateway, component, "UNKNOWN")
        return set()
    fresh = {sample.component: sample for sample in receipt.samples}
    new: set[str] = set()
    for component in Observations.model_fields:
        observation = getattr(message.observations, component)
        if component == "lan_egress":
            _set(conn, gateway, component, "UNKNOWN")
            continue
        if not isinstance(observation, KnownObservation):
            _set(conn, gateway, component, observation.status)
            continue
        checked = message.uptime_seconds - observation.sample.age_seconds
        identity = observation.sample.sample_id
        if identity != sample_identity(message.boot_id, component, checked):
            _set(conn, gateway, component, "UNKNOWN")
            continue
        sample = fresh.get(component)
        expiry = sample.expires_ms if sample is not None else now
        prior = row(
            conn,
            "SELECT * FROM ordered_samples WHERE gateway_id=:id AND component=:component",
            id=gateway,
            component=component,
        )
        if prior is not None and checked < int(prior["checked_uptime"]):
            _set(conn, gateway, component, "STALE")
            continue
        if prior is not None and checked == int(prior["checked_uptime"]):
            if prior["epoch"] != epoch or prior["status"] != observation.status:
                _set(conn, gateway, component, "UNKNOWN")
                continue
            expiry = min(expiry, int(prior["expires_ms"]))
            execute(
                conn,
                """
                UPDATE ordered_samples SET expires_ms=:expiry
                WHERE gateway_id=:id AND component=:component
                """,
                id=gateway,
                component=component,
                expiry=expiry,
            )
            current = row(
                conn,
                """
                SELECT * FROM component_evidence WHERE gateway_id=:id AND component=:component
                """,
                id=gateway,
                component=component,
            )
            if (
                current is None
                or current["sample_id"] != identity
                or current["status"] != observation.status
            ):
                _set(conn, gateway, component, "STALE")
                continue
            expiry = min(expiry, int(current["expires_ms"]))
        else:
            # Even an expired new measurement advances the durable source watermark.
            execute(
                conn,
                """
                INSERT INTO ordered_samples(
                    gateway_id,component,checked_uptime,status,epoch,expires_ms
                ) VALUES (:id,:component,:checked,:status,:epoch,:expiry)
                ON CONFLICT(gateway_id,component) DO UPDATE SET
                    checked_uptime=excluded.checked_uptime,status=excluded.status,
                    epoch=excluded.epoch,expires_ms=excluded.expires_ms
                """,
                id=gateway,
                component=component,
                checked=checked,
                status=observation.status,
                epoch=epoch,
                expiry=expiry,
            )
            if expiry > now:
                new.add(component)
        status = observation.status if expiry > now else "STALE"
        _set(conn, gateway, component, status, identity, expiry)
    return new
