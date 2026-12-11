"""Keep current reachability truthful even when detailed incident history is full."""

from sqlalchemy import Connection

from signum.protocol.models import ProtocolError
from signum.storage.incidents import CATEGORY, record_reachability
from signum.storage.retention import prune_completed
from signum.storage.sql import execute, row

RETRY_MS = 30_000


def _count(conn: Connection, gateway: str) -> int:
    result = row(
        conn,
        "SELECT count(*) AS n FROM reachability_events WHERE gateway_id=:id",
        id=gateway,
    )
    if result is None:
        raise ProtocolError("UNAVAILABLE")
    return int(result["n"])


def _room(conn: Connection, gateway: str, epoch: str, now: int, cap: int) -> bool:
    # Reserve both OPEN and RECOVERED before admitting a new detailed episode.
    if _count(conn, gateway) <= cap - 2:
        return True
    prune_completed(conn, gateway, CATEGORY, epoch, now)
    return _count(conn, gateway) <= cap - 2


def _append(conn: Connection, gateway: str, outage: str, kind: str, epoch: str, now: int) -> None:
    execute(
        conn,
        """
        INSERT INTO reachability_events(gateway_id,outage_id,kind,epoch,observed_ms)
        VALUES (:id,:outage,:kind,:epoch,:now)
        """,
        id=gateway,
        outage=outage,
        kind=kind,
        epoch=epoch,
        now=now,
    )
    record_reachability(conn, gateway, outage, kind, epoch, now)


def open_outage(
    conn: Connection, gateway: str, outage: str, epoch: str, now: int, cap: int
) -> None:
    active = row(
        conn, "SELECT outage_id FROM reachability_pressure WHERE gateway_id=:id", id=gateway
    )
    if active is not None and active["outage_id"] is not None:
        raise ProtocolError("UNAVAILABLE")
    if _room(conn, gateway, epoch, now, cap):
        _append(conn, gateway, outage, "LOST", epoch, now)
        return
    execute(
        conn,
        """
        INSERT INTO reachability_pressure(
            gateway_id,deferred_opens,promoted_opens,unrecorded_recoveries,
            outage_id,opened_epoch,opened_ms,retry_epoch,retry_ms
        ) VALUES (:id,1,0,0,:outage,:epoch,:now,:epoch,:now)
        ON CONFLICT(gateway_id) DO UPDATE SET
            deferred_opens=deferred_opens+1,outage_id=excluded.outage_id,
            opened_epoch=excluded.opened_epoch,opened_ms=excluded.opened_ms,
            retry_epoch=excluded.retry_epoch,retry_ms=excluded.retry_ms
        """,
        id=gateway,
        outage=outage,
        epoch=epoch,
        now=now,
    )


def promote(
    conn: Connection,
    gateway: str,
    outage: str,
    epoch: str,
    now: int,
    cap: int,
    *,
    force: bool = False,
) -> bool:
    active = row(conn, "SELECT * FROM reachability_pressure WHERE gateway_id=:id", id=gateway)
    if active is None or active["outage_id"] is None:
        return True
    if active["outage_id"] != outage:
        raise ProtocolError("UNAVAILABLE")
    if not force and active["retry_epoch"] == epoch and now - int(active["retry_ms"]) < RETRY_MS:
        return False
    if not _room(conn, gateway, epoch, now, cap):
        execute(
            conn,
            "UPDATE reachability_pressure SET retry_epoch=:epoch,retry_ms=:now "
            "WHERE gateway_id=:id",
            id=gateway,
            epoch=epoch,
            now=now,
        )
        return False
    # Keep the actual original detection identity and epoch. Never invent fresh
    # observations to make delayed history appear contemporaneous.
    _append(conn, gateway, outage, "LOST", str(active["opened_epoch"]), int(active["opened_ms"]))
    execute(
        conn,
        """
        UPDATE reachability_pressure SET promoted_opens=promoted_opens+1,
            outage_id=NULL,opened_epoch=NULL,opened_ms=NULL,retry_epoch=NULL,retry_ms=NULL
        WHERE gateway_id=:id
        """,
        id=gateway,
    )
    return True


def recover_outage(
    conn: Connection, gateway: str, outage: str, epoch: str, now: int, cap: int
) -> None:
    if promote(conn, gateway, outage, epoch, now, cap, force=True):
        # A previously admitted OPEN owns its recovery slot. A legacy database
        # may already have filled the last slot with OPEN; permit its one close.
        if _count(conn, gateway) > cap:
            raise ProtocolError("UNAVAILABLE")
        _append(conn, gateway, outage, "RECOVERED", epoch, now)
        return
    execute(
        conn,
        """
        UPDATE reachability_pressure SET unrecorded_recoveries=unrecorded_recoveries+1,
            outage_id=NULL,opened_epoch=NULL,opened_ms=NULL,retry_epoch=NULL,retry_ms=NULL
        WHERE gateway_id=:id AND outage_id=:outage
        """,
        id=gateway,
        outage=outage,
    )
