"""Read-only persisted delivery diagnostics, independent of the runtime epoch."""

import sqlite3
from contextlib import closing
from pathlib import Path

FIELDS = (
    "pending",
    "inflight",
    "terminal_unknown",
    "permanent_failures",
    "accepted",
    "coalesced",
    "open_incident_terminal_failures",
    "manual_hold",
    "recorded_pause_delay_ms",
    "compacted_permanent_failures",
    "compacted_terminal_unknown",
)


class DeliveryDiagnosticsError(RuntimeError):
    """The persisted delivery snapshot could not be read safely."""


def delivery_snapshot(path: Path) -> dict[str, dict[str, int]]:
    channels = {channel: dict.fromkeys(FIELDS, 0) for channel in ("telegram", "email")}
    try:
        if not path.is_file():
            raise DeliveryDiagnosticsError("delivery diagnostics unavailable")
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            revisions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
            if revisions != [("0012_reachability_pressure",)]:
                raise DeliveryDiagnosticsError("delivery diagnostics unavailable")
            rows = conn.execute(
                """
                SELECT o.channel,
                    count(CASE WHEN o.state IN ('QUEUED','RETRY') OR
                        (o.state='UNKNOWN' AND o.due_ms IS NOT NULL) THEN 1 END),
                    count(CASE WHEN o.state='INFLIGHT' THEN 1 END),
                    count(CASE WHEN o.state='UNKNOWN' AND o.due_ms IS NULL THEN 1 END),
                    count(CASE WHEN o.state='PERM_FAILED' THEN 1 END),
                    count(CASE WHEN o.state='ACCEPTED' THEN 1 END),
                    count(CASE WHEN o.state='COALESCED' THEN 1 END),
                    count(CASE WHEN i.state='OPEN' AND (
                        o.state='PERM_FAILED' OR
                        (o.state='UNKNOWN' AND o.due_ms IS NULL)) THEN 1 END)
                FROM notification_outbox o JOIN incident_events e USING(event_id)
                JOIN incidents i USING(incident_id)
                GROUP BY o.channel
                """
            ).fetchall()
            for channel, *values in rows:
                if channel not in channels or any(type(v) is not int or v < 0 for v in values):
                    raise DeliveryDiagnosticsError("delivery diagnostics unavailable")
                channels[channel].update(zip(FIELDS[:7], values, strict=True))
            for channel, delay in conn.execute(
                "SELECT channel,delay_ms FROM delivery_channel_pause"
            ):
                if channel not in channels or (
                    delay is not None and (type(delay) is not int or delay <= 0)
                ):
                    raise DeliveryDiagnosticsError("delivery diagnostics unavailable")
                channels[channel]["manual_hold"] = int(delay is None)
                channels[channel]["recorded_pause_delay_ms"] = delay if delay is not None else 0
            for channel, permanent, unknown in conn.execute(
                """
                SELECT channel,sum(permanent_failures),sum(terminal_unknown)
                FROM retention_delivery_totals GROUP BY channel
                """
            ):
                if channel not in channels or any(
                    type(value) is not int or value < 0 for value in (permanent, unknown)
                ):
                    raise DeliveryDiagnosticsError("delivery diagnostics unavailable")
                channels[channel]["compacted_permanent_failures"] = permanent
                channels[channel]["compacted_terminal_unknown"] = unknown
            return channels
    except (OSError, sqlite3.Error):
        raise DeliveryDiagnosticsError("delivery diagnostics unavailable") from None
