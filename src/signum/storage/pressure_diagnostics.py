"""Local read-only pressure view, independent of the runtime and admission epoch."""

import sqlite3
from contextlib import closing
from pathlib import Path

from signum.storage.components import CATEGORIES
from signum.storage.incidents import CATEGORY, MAX_COMPONENT_EPISODES
from signum.storage.monitoring import MAX_REACHABILITY_EVENTS

CATEGORIES_ALL = (*CATEGORIES.values(), "BOTH_VPN_DOWN", CATEGORY)


class PressureDiagnosticsError(RuntimeError):
    """Pressure status could not be read."""


def pressure_snapshot(path: Path) -> list[dict[str, str | int]]:
    try:
        if not path.is_file():
            raise PressureDiagnosticsError("pressure diagnostics unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA busy_timeout=1000")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            if conn.execute("SELECT version_num FROM alembic_version").fetchall() != [
                ("0012_reachability_pressure",)
            ]:
                raise PressureDiagnosticsError("pressure diagnostics unavailable")
            counts = {
                (gateway, category): (retained, opened, pending)
                for gateway, category, retained, opened, pending in conn.execute("""
                    WITH episodes AS (
                        SELECT i.gateway_id,i.category,i.state,
                            EXISTS (
                                SELECT 1 FROM incident_events e
                                JOIN notification_outbox o USING(event_id)
                                WHERE e.incident_id=i.incident_id AND (
                                    o.state IN ('QUEUED','RETRY','INFLIGHT')
                                    OR (o.state='UNKNOWN' AND o.due_ms IS NOT NULL)
                                )
                            ) AS pending
                        FROM incidents i
                    )
                    SELECT gateway_id,category,count(*),
                        sum(CASE WHEN state='OPEN' THEN 1 ELSE 0 END),sum(pending)
                    FROM episodes GROUP BY gateway_id,category
                """)
            }
            events = dict(
                conn.execute(
                    "SELECT gateway_id,count(*) FROM reachability_events GROUP BY gateway_id"
                )
            )
            deferred = {
                (gateway, category): count
                for gateway, category, count in conn.execute(
                    "SELECT gateway_id,category,deferred_count FROM component_pressure"
                )
            }
            reachability = {
                gateway: (opened, promoted, missed, active)
                for gateway, opened, promoted, missed, active in conn.execute("""
                    SELECT gateway_id,deferred_opens,promoted_opens,unrecorded_recoveries,
                        outage_id IS NOT NULL FROM reachability_pressure
                """)
            }
            result: list[dict[str, str | int]] = []
            for gateway, enabled in conn.execute(
                "SELECT gateway_id,enabled FROM gateways ORDER BY gateway_id"
            ):
                for category in CATEGORIES_ALL:
                    retained, opened, pending = counts.get((gateway, category), (0, 0, 0))
                    units = events.get(gateway, 0) if category == CATEGORY else retained
                    limit = (
                        MAX_REACHABILITY_EVENTS if category == CATEGORY else MAX_COMPONENT_EPISODES
                    )
                    delayed, promoted, missed, active = (
                        reachability.get(gateway, (0, 0, 0, 0))
                        if category == CATEGORY
                        else (0, 0, 0, 0)
                    )
                    result.append(
                        {
                            "gateway_id": gateway,
                            "enabled": enabled,
                            "category": category,
                            "retained_episodes": retained,
                            "open_episodes": opened,
                            "pending_episodes": pending,
                            "capacity_units": units,
                            "capacity_limit": limit,
                            "at_capacity": int(units >= limit),
                            "deferred_thresholds": deferred.get((gateway, category), 0),
                            "deferred_outages": delayed,
                            "promoted_outages": promoted,
                            "unrecorded_recoveries": missed,
                            "active_deferred_outage": active,
                        }
                    )
            return result
    except (OSError, sqlite3.Error):
        raise PressureDiagnosticsError("pressure diagnostics unavailable") from None
