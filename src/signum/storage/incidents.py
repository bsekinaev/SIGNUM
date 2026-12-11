"""Atomic incident transitions and provider-independent delivery intents."""

import secrets

from sqlalchemy import Connection

from signum.protocol.models import ProtocolError
from signum.storage.correlation import correlate, release_remaining, suppress_child_recovery
from signum.storage.retention import prune_completed
from signum.storage.sql import execute, row

CATEGORY = "REACHABILITY_LOST"
CHANNELS = ("telegram", "email")
MAX_COMPONENT_EPISODES = 2048


def record_reachability(
    conn: Connection, gateway_id: str, outage_id: str, kind: str, epoch: str, now: int
) -> None:
    source = row(
        conn,
        """
        SELECT event_id FROM reachability_events
        WHERE gateway_id=:gateway AND outage_id=:episode AND kind=:kind
        """,
        gateway=gateway_id,
        episode=outage_id,
        kind=kind,
    )
    if source is None:
        raise ProtocolError("UNAVAILABLE")
    if kind not in ("LOST", "RECOVERED"):
        raise ProtocolError("UNAVAILABLE")
    _transition(
        conn,
        gateway_id,
        CATEGORY,
        outage_id,
        "OPEN" if kind == "LOST" else "RECOVERED",
        epoch,
        now,
        int(source["event_id"]),
        CHANNELS,
    )


def record_component(
    conn: Connection, gateway_id: str, category: str, event_kind: str, epoch: str, now: int
) -> None:
    channels = CHANNELS if category in ("BOTH_VPN_DOWN", "WAN_DOWN") else ("telegram",)
    if event_kind == "OPEN":
        count = row(
            conn,
            "SELECT count(*) AS n FROM incidents WHERE gateway_id=:gateway AND category=:category",
            gateway=gateway_id,
            category=category,
        )
        if count is None:
            raise ProtocolError("UNAVAILABLE")
        if int(count["n"]) >= MAX_COMPONENT_EPISODES:
            removed = prune_completed(conn, gateway_id, category, epoch, now)
            if int(count["n"]) - removed >= MAX_COMPONENT_EPISODES:
                # A confirmed component failure cannot consume the reachability
                # receipt when only protected history remains. Count the deferred
                # threshold crossing, not a fabricated incident or recovery.
                execute(
                    conn,
                    """
                    INSERT INTO component_pressure(
                        gateway_id,category,deferred_count,last_epoch,last_ms
                    ) VALUES (:gateway,:category,1,:epoch,:now)
                    ON CONFLICT(gateway_id,category) DO UPDATE SET
                        deferred_count=deferred_count+1,
                        last_epoch=excluded.last_epoch,last_ms=excluded.last_ms
                    """,
                    gateway=gateway_id,
                    category=category,
                    epoch=epoch,
                    now=now,
                )
                return
        episode = secrets.token_hex(16)
    else:
        active = row(
            conn,
            """
            SELECT episode_id FROM incidents WHERE gateway_id=:gateway
            AND category=:category AND state='OPEN'
            """,
            gateway=gateway_id,
            category=category,
        )
        if active is None:
            raise ProtocolError("UNAVAILABLE")
        episode = str(active["episode_id"])
    _transition(conn, gateway_id, category, episode, event_kind, epoch, now, None, channels)


def _transition(
    conn: Connection,
    gateway_id: str,
    category: str,
    outage_id: str,
    event_kind: str,
    epoch: str,
    now: int,
    source_id: int | None,
    channels: tuple[str, ...],
) -> None:
    if event_kind == "OPEN":
        execute(
            conn,
            """
            INSERT INTO incidents(gateway_id,category,episode_id,state,opened_epoch,opened_ms)
            VALUES (:gateway,:category,:episode,'OPEN',:epoch,:now)
            """,
            gateway=gateway_id,
            category=category,
            episode=outage_id,
            epoch=epoch,
            now=now,
        )
    incident = row(
        conn,
        """
        SELECT incident_id,state FROM incidents
        WHERE gateway_id=:gateway AND category=:category AND episode_id=:episode
        """,
        gateway=gateway_id,
        category=category,
        episode=outage_id,
    )
    if incident is None or incident["state"] != "OPEN":
        raise ProtocolError("UNAVAILABLE")
    incident_id = int(incident["incident_id"])
    if event_kind == "RECOVERED":
        execute(
            conn,
            """
            UPDATE incidents SET state='RECOVERED',closed_epoch=:epoch,closed_ms=:now
            WHERE incident_id=:id
            """,
            epoch=epoch,
            now=now,
            id=incident_id,
        )
        # Never overwrite an in-flight or accepted attempt.
        execute(
            conn,
            """
            UPDATE notification_outbox SET state='COALESCED',reason='OBSOLETE_OPEN',
                schedule_epoch=NULL,due_ms=NULL,delay_ms=NULL
            WHERE (state IN ('QUEUED','RETRY') OR (state='UNKNOWN' AND due_ms IS NOT NULL))
            AND event_id IN (
                SELECT event_id FROM incident_events WHERE incident_id=:id AND kind='OPEN'
            )
            """,
            id=incident_id,
        )
    execute(
        conn,
        """
        INSERT INTO incident_events(incident_id,kind,epoch,observed_ms,source_event_id)
        VALUES (:id,:kind,:epoch,:now,:source)
        """,
        id=incident_id,
        kind=event_kind,
        epoch=epoch,
        now=now,
        source=source_id,
    )
    event = row(
        conn,
        "SELECT event_id FROM incident_events WHERE incident_id=:id AND kind=:kind",
        id=incident_id,
        kind=event_kind,
    )
    if event is None:
        raise ProtocolError("UNAVAILABLE")
    for channel in channels:
        execute(
            conn,
            """
            INSERT INTO notification_outbox(event_id,channel,state)
            VALUES (:event,:channel,'QUEUED')
            """,
            event=int(event["event_id"]),
            channel=channel,
        )
    if category == "BOTH_VPN_DOWN":
        if event_kind == "OPEN":
            correlate(conn, gateway_id, epoch, now)
        else:
            release_remaining(conn, gateway_id)
    elif category in ("MAIN_VPN_DOWN", "TORRENT_VPN_DOWN") and event_kind == "RECOVERED":
        suppress_child_recovery(conn, incident_id)


def revoke_gateway(conn: Connection, gateway_id: str) -> None:
    # Administrative revocation is not evidence of recovery.
    execute(
        conn,
        """
        UPDATE notification_outbox SET state='COALESCED',reason='DISABLED_GATEWAY',
            schedule_epoch=NULL,due_ms=NULL,delay_ms=NULL
        WHERE (state IN ('QUEUED','RETRY') OR (state='UNKNOWN' AND due_ms IS NOT NULL))
        AND event_id IN (
            SELECT e.event_id FROM incident_events e JOIN incidents i USING(incident_id)
            WHERE i.gateway_id=:gateway
        )
        """,
        gateway=gateway_id,
    )
