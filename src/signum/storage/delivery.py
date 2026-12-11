"""Persistent delivery queue. Provider calls must happen outside writer transactions."""

import secrets
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import Connection, RowMapping

from signum.storage.sql import execute, row
from signum.storage.store import AdmissionStore, _writer

Channel = Literal["telegram", "email"]
Outcome = Literal["ACCEPTED", "RETRY", "PERM_FAILED", "UNKNOWN"]
MAX_ATTEMPTS = 6
LEASE_MS = 60_000
MAX_ITEM_DELAY_MS = 86_400_000
MAX_RETRY_AFTER_MS = 30 * MAX_ITEM_DELAY_MS


@dataclass(frozen=True)
class Lease:
    outbox_id: int
    token: str = field(repr=False)
    channel: Channel
    gateway_id: str
    category: str
    episode_id: str
    kind: str
    attempt_no: int


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    retry_after_ms: int = 0
    hold: bool = False

    def __post_init__(self) -> None:
        if self.outcome not in ("ACCEPTED", "RETRY", "PERM_FAILED", "UNKNOWN"):
            raise ValueError("invalid delivery outcome")
        if (
            type(self.retry_after_ms) is not int
            or not 0 <= self.retry_after_ms <= MAX_RETRY_AFTER_MS
            or type(self.hold) is not bool
            or (self.retry_after_ms and self.outcome != "RETRY")
            or (self.hold and (self.outcome != "RETRY" or self.retry_after_ms != 0))
        ):
            raise ValueError("invalid retry delay")


def _load(conn: Connection, outbox_id: int) -> RowMapping | None:
    return row(
        conn,
        """
        SELECT o.*,e.kind,i.gateway_id,i.category,i.episode_id,i.state AS incident_state,g.enabled
        FROM notification_outbox o JOIN incident_events e USING(event_id)
        JOIN incidents i USING(incident_id) JOIN gateways g USING(gateway_id)
        WHERE o.outbox_id=:id
        """,
        id=outbox_id,
    )


def _obsolete(item: RowMapping) -> str | None:
    if not item["enabled"]:
        return "DISABLED_GATEWAY"
    if item["kind"] == "OPEN" and item["incident_state"] == "RECOVERED":
        return "OBSOLETE_OPEN"
    return None


def _settle(conn: Connection, item: RowMapping, result: Result, epoch: str, now: int) -> None:
    execute(
        conn,
        """
        UPDATE delivery_attempts SET outcome=:outcome,finished_epoch=:epoch,finished_ms=:now
        WHERE lease_token=:token AND outcome='INFLIGHT'
        """,
        outcome=result.outcome,
        epoch=epoch,
        now=now,
        token=item["lease_token"],
    )
    state: str = result.outcome
    reason = None
    delay = None
    if result.outcome in ("RETRY", "UNKNOWN"):
        reason = _obsolete(item)
        if reason:
            state = "COALESCED"
        elif int(item["attempt_count"]) < MAX_ATTEMPTS:
            delay = max(
                min(3_600_000, 15_000 * 2 ** (int(item["attempt_count"]) - 1)),
                min(MAX_ITEM_DELAY_MS, result.retry_after_ms),
            )
        elif result.outcome == "RETRY":
            state = "PERM_FAILED"
    execute(
        conn,
        """
        UPDATE notification_outbox SET state=:state,reason=:reason,
            schedule_epoch=:schedule,due_ms=:due,delay_ms=:delay,
            lease_token=NULL,lease_epoch=NULL,lease_until_ms=NULL WHERE outbox_id=:id
        """,
        state=state,
        reason=reason,
        schedule=epoch if delay is not None else None,
        due=now + delay if delay is not None else None,
        delay=delay,
        id=item["outbox_id"],
    )
    if result.retry_after_ms or result.hold:
        execute(
            conn,
            """
            INSERT INTO delivery_channel_pause(channel,epoch,until_ms,delay_ms)
            VALUES (:channel,:epoch,:until,:delay)
            ON CONFLICT(channel) DO UPDATE SET epoch=excluded.epoch,
                until_ms=excluded.until_ms,delay_ms=excluded.delay_ms
            """,
            channel=item["channel"],
            epoch=epoch,
            until=None if result.hold else now + result.retry_after_ms,
            delay=None if result.hold else result.retry_after_ms,
        )


class DeliveryQueue:
    """One active lease per channel, fenced by the current admission epoch."""

    def __init__(self, store: AdmissionStore) -> None:
        self.store = store

    def claim(self, channel: Channel) -> Lease | None:
        if channel not in ("telegram", "email"):
            raise ValueError("invalid channel")
        with _writer(self.store.engine) as conn:
            now = self.store._now(conn)
            epoch = self.store.epoch
            result = self._claim(conn, channel, epoch, now)
            self.store._advance(conn, now)
            return result

    def _claim(self, conn: Connection, channel: Channel, epoch: str, now: int) -> Lease | None:
        active = row(
            conn,
            "SELECT outbox_id FROM notification_outbox WHERE channel=:c AND state='INFLIGHT'",
            c=channel,
        )
        if active is not None:
            item = _load(conn, int(active["outbox_id"]))
            assert item is not None
            if item["lease_epoch"] == epoch and int(item["lease_until_ms"]) > now:
                return None
            # Unknown whether the provider accepted before process/lease loss.
            _settle(conn, item, Result("UNKNOWN"), epoch, now)

        # Monotonic deadlines from another epoch cannot be interpreted. Rebase
        # with the full original delay, conservatively, once per new epoch.
        execute(
            conn,
            """
            UPDATE notification_outbox SET schedule_epoch=:epoch,due_ms=:now+delay_ms
            WHERE channel=:c AND schedule_epoch!=:epoch AND due_ms IS NOT NULL
            """,
            epoch=epoch,
            now=now,
            c=channel,
        )
        execute(
            conn,
            """
            UPDATE delivery_channel_pause SET epoch=:epoch,until_ms=:now+delay_ms
            WHERE channel=:c AND epoch!=:epoch
            """,
            epoch=epoch,
            now=now,
            c=channel,
        )
        pause = row(conn, "SELECT until_ms FROM delivery_channel_pause WHERE channel=:c", c=channel)
        if pause is not None and (pause["until_ms"] is None or int(pause["until_ms"]) > now):
            return None
        candidate = row(
            conn,
            """
            SELECT o.outbox_id FROM notification_outbox o
            JOIN incident_events e USING(event_id) JOIN incidents i USING(incident_id)
            JOIN gateways g USING(gateway_id)
            WHERE o.channel=:c AND g.enabled=1 AND o.attempt_count<:max
                AND (o.state='QUEUED' OR (o.state IN ('RETRY','UNKNOWN') AND o.due_ms<=:now))
                AND (e.kind!='OPEN' OR i.state='OPEN')
            ORDER BY o.outbox_id LIMIT 1
            """,
            c=channel,
            max=MAX_ATTEMPTS,
            now=now,
        )
        if candidate is None:
            return None
        item = _load(conn, int(candidate["outbox_id"]))
        assert item is not None
        token = secrets.token_hex(32)
        attempt = int(item["attempt_count"]) + 1
        execute(
            conn,
            """
            UPDATE notification_outbox SET state='INFLIGHT',attempt_count=:attempt,
                schedule_epoch=NULL,due_ms=NULL,delay_ms=NULL,
                lease_token=:token,lease_epoch=:epoch,lease_until_ms=:until
            WHERE outbox_id=:id
            """,
            attempt=attempt,
            token=token,
            epoch=epoch,
            until=now + LEASE_MS,
            id=item["outbox_id"],
        )
        execute(
            conn,
            """
            INSERT INTO delivery_attempts(outbox_id,attempt_no,lease_token,epoch,started_ms,outcome)
            VALUES (:id,:attempt,:token,:epoch,:now,'INFLIGHT')
            """,
            id=item["outbox_id"],
            attempt=attempt,
            token=token,
            epoch=epoch,
            now=now,
        )
        return Lease(
            outbox_id=int(item["outbox_id"]),
            token=token,
            channel=channel,
            gateway_id=str(item["gateway_id"]),
            category=str(item["category"]),
            episode_id=str(item["episode_id"]),
            kind=str(item["kind"]),
            attempt_no=attempt,
        )

    def finish(self, lease: Lease, result: Result) -> bool:
        """False for stale lease; never overwrite a newer attempt."""
        with _writer(self.store.engine) as conn:
            now = self.store._now(conn)
            item = _load(conn, lease.outbox_id)
            if (
                item is None
                or item["state"] != "INFLIGHT"
                or item["lease_token"] != lease.token
                or item["channel"] != lease.channel
                or item["lease_epoch"] != self.store.epoch
                or int(item["lease_until_ms"]) <= now
            ):
                return False
            _settle(conn, item, result, self.store.epoch, now)
            self.store._advance(conn, now)
            return True
