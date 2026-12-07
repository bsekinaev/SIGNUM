"""Debounce distinct fresh component observations without inferring outage causes."""

from sqlalchemy import Connection

from signum.protocol.models import Heartbeat, KnownObservation
from signum.storage.incidents import record_component
from signum.storage.sql import execute, row

FAIL_THRESHOLD = 3
RECOVERY_THRESHOLD = 2
MAX_STREAK_GAP_MS = 60_000
CATEGORIES = {
    "wan": "WAN_DOWN",
    "main": "MAIN_VPN_DOWN",
    "torrent": "TORRENT_VPN_DOWN",
    "dns": "DNS_DOWN",
    "health_core": "HEALTH_CORE_DOWN",
}


def reset_streaks(conn: Connection, gateway: str | None = None) -> None:
    if gateway is None:
        execute(conn, "DELETE FROM component_streaks")
    else:
        execute(conn, "DELETE FROM component_streaks WHERE gateway_id=:id", id=gateway)


def _clear(conn: Connection, gateway: str, category: str) -> None:
    execute(
        conn,
        "DELETE FROM component_streaks WHERE gateway_id=:id AND category=:category",
        id=gateway,
        category=category,
    )


def _advance(
    conn: Connection,
    gateway: str,
    category: str,
    direction: str | None,
    fresh: bool,
    expiry: int,
    epoch: str,
    now: int,
) -> None:
    if direction is None or expiry <= now:
        _clear(conn, gateway, category)
        return
    active = row(
        conn,
        """
        SELECT incident_id FROM incidents WHERE gateway_id=:id
        AND category=:category AND state='OPEN'
        """,
        id=gateway,
        category=category,
    )
    if (active is None and direction == "OK") or (active is not None and direction == "FAIL"):
        _clear(conn, gateway, category)
        return
    prior = row(
        conn,
        "SELECT * FROM component_streaks WHERE gateway_id=:id AND category=:category",
        id=gateway,
        category=category,
    )
    if prior is not None and (prior["direction"] != direction or int(prior["expires_ms"]) <= now):
        _clear(conn, gateway, category)
        prior = None
    if not fresh:
        if prior is not None:
            execute(
                conn,
                """
                UPDATE component_streaks SET expires_ms=min(expires_ms,:expiry)
                WHERE gateway_id=:id AND category=:category
                """,
                expiry=expiry,
                id=gateway,
                category=category,
            )
        return
    count = 1 if prior is None else int(prior["count"]) + 1
    threshold = FAIL_THRESHOLD if direction == "FAIL" else RECOVERY_THRESHOLD
    if count >= threshold:
        record_component(
            conn, gateway, category, "OPEN" if direction == "FAIL" else "RECOVERED", epoch, now
        )
        _clear(conn, gateway, category)
        return
    execute(
        conn,
        """
        INSERT INTO component_streaks(gateway_id,category,direction,count,expires_ms)
        VALUES (:id,:category,:direction,:count,:expiry)
        ON CONFLICT(gateway_id,category) DO UPDATE SET direction=excluded.direction,
            count=excluded.count,expires_ms=excluded.expires_ms
        """,
        id=gateway,
        category=category,
        direction=direction,
        count=count,
        expiry=min(expiry, now + MAX_STREAK_GAP_MS),
    )


def _ordered(conn: Connection, message: Heartbeat, component: str, new: bool) -> bool:
    observation = getattr(message.observations, component)
    if not new or not isinstance(observation, KnownObservation):
        return False
    checked = message.uptime_seconds - observation.sample.age_seconds
    previous = row(
        conn,
        "SELECT * FROM component_watermarks WHERE gateway_id=:id AND component=:component",
        id=message.gateway_id,
        component=component,
    )
    if (
        previous is not None
        and previous["boot_id"] == message.boot_id
        and checked <= int(previous["checked_uptime"])
    ):
        return False
    execute(
        conn,
        """
        INSERT INTO component_watermarks(gateway_id,component,boot_id,checked_uptime,sample_id)
        VALUES (:id,:component,:boot,:checked,:sample)
        ON CONFLICT(gateway_id,component) DO UPDATE SET boot_id=excluded.boot_id,
            checked_uptime=excluded.checked_uptime,sample_id=excluded.sample_id
        """,
        id=message.gateway_id,
        component=component,
        boot=message.boot_id,
        checked=checked,
        sample=observation.sample.sample_id,
    )
    return True


def observe(
    conn: Connection, message: Heartbeat, newly_recorded: set[str], epoch: str, now: int
) -> None:
    gateway = message.gateway_id
    states: dict[str, str] = {}
    expiries: dict[str, int] = {}
    ordered: dict[str, bool] = {}
    for component, category in CATEGORIES.items():
        evidence = row(
            conn,
            """
            SELECT status,expires_ms FROM component_evidence
            WHERE gateway_id=:id AND component=:component
            """,
            id=gateway,
            component=component,
        )
        expiry = int(evidence["expires_ms"]) if evidence and evidence["expires_ms"] else now
        status = str(evidence["status"]) if evidence and expiry > now else "UNKNOWN"
        is_new = component in newly_recorded
        fresh = _ordered(conn, message, component, is_new)
        # Only the last ordered sample may contribute known evidence to correlation.
        if status in ("OK", "DOWN", "DEGRADED", "DISABLED"):
            observation = getattr(message.observations, component)
            watermark = row(
                conn,
                """
                SELECT boot_id,sample_id FROM component_watermarks
                WHERE gateway_id=:id AND component=:component
                """,
                id=gateway,
                component=component,
            )
            if (
                not isinstance(observation, KnownObservation)
                or watermark is None
                or watermark["boot_id"] != message.boot_id
                or watermark["sample_id"] != observation.sample.sample_id
            ):
                status = "UNKNOWN"
                execute(
                    conn,
                    """
                    UPDATE component_evidence SET status='UNKNOWN',sample_id=NULL,expires_ms=NULL
                    WHERE gateway_id=:id AND component=:component
                    """,
                    id=gateway,
                    component=component,
                )
        states[component] = status
        expiries[component] = expiry
        ordered[component] = fresh
        direction = {"DOWN": "FAIL", "OK": "OK"}.get(status)
        _advance(conn, gateway, category, direction, fresh, expiry, epoch, now)

    # WAN must be affirmatively healthy, and both VPN observations must be
    # distinct and ordered in this same accepted heartbeat to advance.
    direction = None
    if states["wan"] == "OK" and all(states[c] in ("OK", "DOWN") for c in ("main", "torrent")):
        direction = "FAIL" if states["main"] == states["torrent"] == "DOWN" else "OK"
    _advance(
        conn,
        gateway,
        "BOTH_VPN_DOWN",
        direction,
        ordered["main"] and ordered["torrent"],
        min(expiries[c] for c in ("wan", "main", "torrent")),
        epoch,
        now,
    )
