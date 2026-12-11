"""Explicit offline operator action for an indefinite delivery channel hold."""

from datetime import UTC, datetime

from sqlalchemy import Engine

from signum.storage.delivery import Channel
from signum.storage.sql import execute, row
from signum.storage.store import _writer


class HoldReleaseError(RuntimeError):
    """The requested hold release was refused."""


def release_hold(engine: Engine, channel: Channel) -> None:
    """Caller must hold the offline database owner lock and verify provider clearance."""
    if channel not in ("telegram", "email"):
        raise HoldReleaseError("hold release refused")
    with _writer(engine) as conn:
        hold = row(
            conn,
            "SELECT epoch FROM delivery_channel_pause WHERE channel=:c AND until_ms IS NULL",
            c=channel,
        )
        if hold is None:
            raise HoldReleaseError("hold release refused")
        if (
            row(
                conn,
                "SELECT outbox_id FROM notification_outbox WHERE channel=:c AND state='INFLIGHT'",
                c=channel,
            )
            is not None
        ):
            raise HoldReleaseError("hold release refused")
        execute(
            conn,
            """
            INSERT INTO delivery_hold_release(
                channel,release_count,last_released_utc,last_hold_epoch
            ) VALUES (:c,1,:utc,:epoch)
            ON CONFLICT(channel) DO UPDATE SET
                release_count=release_count+1,
                last_released_utc=excluded.last_released_utc,
                last_hold_epoch=excluded.last_hold_epoch
            """,
            c=channel,
            utc=datetime.now(UTC).isoformat(),
            epoch=hold["epoch"],
        )
        execute(
            conn,
            "DELETE FROM delivery_channel_pause WHERE channel=:c AND until_ms IS NULL",
            c=channel,
        )
