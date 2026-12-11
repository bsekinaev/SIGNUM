"""Pressure-triggered compaction of fully resolved episodes, inside the writer transaction.

Never delete sample identities: v1 opaque IDs cannot be safely compacted with
the current wire contract. Never remove active episodes, pending delivery, or in-flight attempts.
Terminal failures in recovered episodes may be compacted with durable counters.
"""

from collections.abc import Sequence

from sqlalchemy import Connection

from signum.storage.sql import execute

BATCH_EPISODES = 16


def prune_completed(conn: Connection, gateway: str, category: str, epoch: str, now: int) -> int:
    ids: Sequence[object] = (
        conn.exec_driver_sql(
            """
            SELECT i.incident_id FROM incidents i
            WHERE i.gateway_id=? AND i.category=? AND i.state='RECOVERED'
                AND NOT EXISTS (
                    SELECT 1 FROM reachability r WHERE r.gateway_id=i.gateway_id
                    AND i.category='REACHABILITY_LOST' AND r.outage_id=i.episode_id
                )
                AND (SELECT count(*) FROM incident_events e WHERE e.incident_id=i.incident_id)=2
                AND NOT EXISTS (
                    SELECT 1 FROM incident_events e WHERE e.incident_id=i.incident_id
                    AND NOT EXISTS (
                        SELECT 1 FROM notification_outbox o WHERE o.event_id=e.event_id
                    )
                )
                AND NOT EXISTS (
                    SELECT 1 FROM incident_events e JOIN notification_outbox o USING(event_id)
                    WHERE e.incident_id=i.incident_id
                    AND NOT (o.state IN ('ACCEPTED','COALESCED','PERM_FAILED')
                        OR (o.state='UNKNOWN' AND o.due_ms IS NULL))
                )
                AND NOT EXISTS (
                    SELECT 1 FROM incident_events e JOIN notification_outbox o USING(event_id)
                    JOIN delivery_attempts a USING(outbox_id)
                    WHERE e.incident_id=i.incident_id AND a.outcome='INFLIGHT'
                )
            ORDER BY EXISTS (
                SELECT 1 FROM incident_events e JOIN notification_outbox o USING(event_id)
                WHERE e.incident_id=i.incident_id AND o.state IN ('PERM_FAILED','UNKNOWN')
            ), i.incident_id LIMIT ?
            """,
            (gateway, category, BATCH_EPISODES),
        )
        .scalars()
        .all()
    )
    for incident in ids:
        # Preserve evidence of terminal delivery failure before deleting any history.
        execute(
            conn,
            """
            INSERT INTO retention_delivery_totals(
                gateway_id,category,channel,permanent_failures,terminal_unknown
            )
            SELECT :gateway,:category,o.channel,
                count(CASE WHEN o.state='PERM_FAILED' THEN 1 END),
                count(CASE WHEN o.state='UNKNOWN' THEN 1 END)
            FROM incident_events e JOIN notification_outbox o USING(event_id)
            WHERE e.incident_id=:id AND o.state IN ('PERM_FAILED','UNKNOWN')
            GROUP BY o.channel
            ON CONFLICT(gateway_id,category,channel) DO UPDATE SET
                permanent_failures=permanent_failures+excluded.permanent_failures,
                terminal_unknown=terminal_unknown+excluded.terminal_unknown
            """,
            gateway=gateway,
            category=category,
            id=incident,
        )
        # Capture precisely the source rows referenced by this episode before deleting FK children.
        sources: Sequence[object] = (
            conn.exec_driver_sql(
                """
                SELECT source_event_id FROM incident_events
                WHERE incident_id=? AND source_event_id IS NOT NULL
                """,
                (incident,),
            )
            .scalars()
            .all()
        )
        execute(
            conn,
            """
            DELETE FROM delivery_attempts WHERE outbox_id IN (
                SELECT o.outbox_id FROM notification_outbox o JOIN incident_events e USING(event_id)
                WHERE e.incident_id=:id
            )
            """,
            id=incident,
        )
        execute(
            conn,
            """
            DELETE FROM notification_outbox WHERE event_id IN (
                SELECT event_id FROM incident_events WHERE incident_id=:id
            )
            """,
            id=incident,
        )
        execute(conn, "DELETE FROM incident_events WHERE incident_id=:id", id=incident)
        execute(conn, "DELETE FROM incidents WHERE incident_id=:id", id=incident)
        for source in sources:
            execute(conn, "DELETE FROM reachability_events WHERE event_id=:id", id=source)
    if ids:
        execute(
            conn,
            """
            INSERT INTO retention_totals(gateway_id,category,episodes_removed,last_epoch,last_ms)
            VALUES (:gateway,:category,:count,:epoch,:now)
            ON CONFLICT(gateway_id,category) DO UPDATE SET
                episodes_removed=episodes_removed+excluded.episodes_removed,
                last_epoch=excluded.last_epoch,last_ms=excluded.last_ms
            """,
            gateway=gateway,
            category=category,
            count=len(ids),
            epoch=epoch,
            now=now,
        )
    return len(ids)
