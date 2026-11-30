"""Atomic reachability incident transitions and provider-independent delivery intents."""

from sqlalchemy import Connection

from signum.protocol.models import ProtocolError
from signum.storage.sql import execute, row

CATEGORY = "REACHABILITY_LOST"
CHANNELS = ("telegram", "email")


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
    if kind == "LOST":
        execute(
            conn,
            """
            INSERT INTO incidents(gateway_id,category,episode_id,state,opened_epoch,opened_ms)
            VALUES (:gateway,:category,:episode,'OPEN',:epoch,:now)
            """,
            gateway=gateway_id,
            category=CATEGORY,
            episode=outage_id,
            epoch=epoch,
            now=now,
        )
        event_kind = "OPEN"
    elif kind == "RECOVERED":
        event_kind = "RECOVERED"
    else:
        raise ProtocolError("UNAVAILABLE")
    incident = row(
        conn,
        """
        SELECT incident_id,state FROM incidents
        WHERE gateway_id=:gateway AND category=:category AND episode_id=:episode
        """,
        gateway=gateway_id,
        category=CATEGORY,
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
        # No worker exists in this slice. Only unsent intents may be coalesced.
        execute(
            conn,
            """
            UPDATE notification_outbox SET state='COALESCED',reason='OBSOLETE_OPEN'
            WHERE state='QUEUED' AND event_id IN (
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
        source=int(source["event_id"]),
    )
    event = row(
        conn,
        "SELECT event_id FROM incident_events WHERE incident_id=:id AND kind=:kind",
        id=incident_id,
        kind=event_kind,
    )
    if event is None:
        raise ProtocolError("UNAVAILABLE")
    for channel in CHANNELS:
        execute(
            conn,
            """
            INSERT INTO notification_outbox(event_id,channel,state)
            VALUES (:event,:channel,'QUEUED')
            """,
            event=int(event["event_id"]),
            channel=channel,
        )


def revoke_gateway(conn: Connection, gateway_id: str) -> None:
    # Administrative revocation is not evidence of recovery.
    execute(
        conn,
        """
        UPDATE notification_outbox SET state='COALESCED',reason='DISABLED_GATEWAY'
        WHERE state='QUEUED' AND event_id IN (
            SELECT e.event_id FROM incident_events e JOIN incidents i USING(incident_id)
            WHERE i.gateway_id=:gateway
        )
        """,
        gateway=gateway_id,
    )
