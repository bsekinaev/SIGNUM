"""Narrow correlation of simultaneous confirmed VPN incidents.

The caller holds the admission writer transaction. Never change a job which
has attempted delivery, and never infer recovery of an individual component.
"""

from sqlalchemy import Connection

from signum.storage.sql import execute


def correlate(conn: Connection, gateway: str, epoch: str, now: int) -> None:
    execute(
        conn,
        """
        UPDATE notification_outbox SET state='COALESCED',reason='CORRELATED_VPN'
        WHERE state='QUEUED' AND attempt_count=0 AND channel='telegram'
        AND event_id IN (
            SELECT e.event_id FROM incident_events e JOIN incidents i USING(incident_id)
            WHERE i.gateway_id=:gateway AND i.category IN ('MAIN_VPN_DOWN','TORRENT_VPN_DOWN')
            AND i.state='OPEN' AND e.kind='OPEN' AND e.epoch=:epoch AND e.observed_ms=:now
        )
        """,
        gateway=gateway,
        epoch=epoch,
        now=now,
    )


def suppress_child_recovery(conn: Connection, incident: int) -> None:
    execute(
        conn,
        """
        UPDATE notification_outbox SET state='COALESCED',reason='CORRELATED_VPN'
        WHERE state='QUEUED' AND attempt_count=0 AND channel='telegram'
        AND event_id IN (
            SELECT event_id FROM incident_events WHERE incident_id=:id AND kind='RECOVERED'
        )
        AND EXISTS (
            SELECT 1 FROM notification_outbox o JOIN incident_events e USING(event_id)
            WHERE e.incident_id=:id AND e.kind='OPEN' AND o.channel='telegram'
            AND o.state='COALESCED' AND o.reason='CORRELATED_VPN' AND o.attempt_count=0
        )
        """,
        id=incident,
    )


def release_remaining(conn: Connection, gateway: str) -> None:
    # Aggregate recovery means at least one VPN works, not necessarily both.
    # An individual outage which continues must become visible to the owner.
    execute(
        conn,
        """
        UPDATE notification_outbox SET state='QUEUED',reason=NULL
        WHERE state='COALESCED' AND reason='CORRELATED_VPN' AND attempt_count=0
        AND event_id IN (
            SELECT e.event_id FROM incident_events e JOIN incidents i USING(incident_id)
            WHERE i.gateway_id=:gateway AND i.category IN ('MAIN_VPN_DOWN','TORRENT_VPN_DOWN')
            AND i.state='OPEN' AND e.kind='OPEN'
        )
        """,
        gateway=gateway,
    )
