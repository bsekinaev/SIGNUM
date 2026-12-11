"""Transactional admission and internal monitoring adapter."""

import re
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Self

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from signum.protocol.admission import (
    Challenge,
    Credential,
    Principal,
    Session,
    accept_heartbeat,
    authenticate,
    challenge_response,
    heartbeat_response,
    issue_challenge,
    new_epoch,
    open_session,
    session_response,
    token_digest,
)
from signum.protocol.models import (
    ChallengeRequest,
    ChallengeResponse,
    Heartbeat,
    HeartbeatResponse,
    ProtocolError,
    SessionRequest,
    SessionResponse,
    parse_wire,
)
from signum.storage import monitoring
from signum.storage.incidents import revoke_gateway
from signum.storage.sql import execute as _execute
from signum.storage.sql import row as _row

Clock = Callable[[], int]


def monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


@contextmanager
def _writer(engine: Engine) -> Iterator[Connection]:
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    except SQLAlchemyError:
        # Do not propagate SQL/parameters/credentials in application errors.
        raise ProtocolError("UNAVAILABLE") from None


def _load_session(conn: Connection, gateway_id: str) -> Session:
    row = _row(conn, "SELECT * FROM sessions WHERE gateway_id=:id", id=gateway_id)
    if row is None:
        raise ProtocolError("SESSION_FENCED")
    challenge = None
    if row["challenge_nonce"] is not None:
        challenge = Challenge(
            nonce=str(row["challenge_nonce"]),
            sequence=int(row["challenge_sequence"]),
            issued_ms=int(row["challenge_issued_ms"]),
            expires_ms=int(row["challenge_expires_ms"]),
        )
    return Session(
        gateway_id=str(row["gateway_id"]),
        boot_id=str(row["boot_id"]),
        session_id=str(row["session_id"]),
        epoch=str(row["epoch"]),
        credential_generation=int(row["credential_generation"]),
        expires_ms=int(row["expires_ms"]),
        transition_ms=int(row["transition_ms"]),
        last_sequence=int(row["last_sequence"]),
        last_digest=bytes(row["last_digest"]) if row["last_digest"] is not None else None,
        last_uptime=int(row["last_uptime"]) if row["last_uptime"] is not None else None,
        challenge=challenge,
    )


def _save_session(conn: Connection, state: Session) -> None:
    challenge = state.challenge
    _execute(
        conn,
        """
        INSERT INTO sessions (
            gateway_id, boot_id, session_id, epoch, credential_generation, expires_ms,
            transition_ms, last_sequence, last_digest, last_uptime, challenge_nonce,
            challenge_sequence, challenge_issued_ms, challenge_expires_ms
        ) VALUES (
            :id, :boot, :sid, :epoch, :generation, :expires, :transition, :seq,
            :digest, :uptime, :nonce, :challenge_seq, :issued, :challenge_expires
        )
        ON CONFLICT(gateway_id) DO UPDATE SET
            boot_id=excluded.boot_id, session_id=excluded.session_id, epoch=excluded.epoch,
            credential_generation=excluded.credential_generation,
            expires_ms=excluded.expires_ms, transition_ms=excluded.transition_ms,
            last_sequence=excluded.last_sequence, last_digest=excluded.last_digest,
            last_uptime=excluded.last_uptime, challenge_nonce=excluded.challenge_nonce,
            challenge_sequence=excluded.challenge_sequence,
            challenge_issued_ms=excluded.challenge_issued_ms,
            challenge_expires_ms=excluded.challenge_expires_ms
        """,
        id=state.gateway_id,
        boot=state.boot_id,
        sid=state.session_id,
        epoch=state.epoch,
        generation=state.credential_generation,
        expires=state.expires_ms,
        transition=state.transition_ms,
        seq=state.last_sequence,
        digest=state.last_digest,
        uptime=state.last_uptime,
        nonce=challenge.nonce if challenge else None,
        challenge_seq=challenge.sequence if challenge else None,
        issued=challenge.issued_ms if challenge else None,
        challenge_expires=challenge.expires_ms if challenge else None,
    )


class AdmissionStore:
    """One explicitly activated server epoch; calls are serialized by SQLite."""

    def __init__(self, engine: Engine, epoch: str, clock: Clock) -> None:
        self.engine = engine
        self.epoch = epoch
        self.clock = clock

    @classmethod
    def activate(cls, engine: Engine, clock: Clock = monotonic_ms) -> Self:
        epoch = new_epoch()
        with _writer(engine) as conn:
            now = clock()
            if now < 0:
                raise ProtocolError("CLOCK_INVALID")
            previous = _row(conn, "SELECT epoch FROM admission_epoch WHERE singleton=1")
            _execute(
                conn,
                """
                INSERT INTO admission_epoch(singleton, epoch, clock_ms) VALUES (1,:epoch,:now)
                ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch,clock_ms=excluded.clock_ms
                """,
                epoch=epoch,
                now=now,
            )
            monitoring.reset_epoch(
                conn, epoch, now, str(previous["epoch"]) if previous is not None else None
            )
        return cls(engine, epoch, clock)

    def _now(self, conn: Connection) -> int:
        row = _row(conn, "SELECT epoch,clock_ms FROM admission_epoch WHERE singleton=1")
        if row is None or row["epoch"] != self.epoch:
            raise ProtocolError("UNAVAILABLE")
        now = self.clock()
        if now < int(row["clock_ms"]):
            raise ProtocolError("CLOCK_INVALID")
        return now

    def _advance(self, conn: Connection, now: int) -> None:
        _execute(conn, "UPDATE admission_epoch SET clock_ms=:now WHERE singleton=1", now=now)

    def _principal(self, conn: Connection, gateway_id: str, token: str) -> Principal:
        row = _row(conn, "SELECT * FROM gateways WHERE gateway_id=:id", id=gateway_id)
        # Same public failure for unknown, disabled, or wrong credential.
        credential = Credential(
            gateway_id,
            int(row["generation"]) if row is not None else 0,
            bytes(row["credential_digest"]) if row is not None else bytes(32),
            bool(row["enabled"]) if row is not None else False,
        )
        return authenticate(credential, gateway_id, token)

    def provision(self, gateway_id: str, *, ordered_samples: bool = False) -> str:
        """Trusted local provisioning only; return random token once after commit."""
        if re.fullmatch(r"gw_[0-9a-f]{32}", gateway_id) is None:
            raise ValueError("invalid gateway identifier")
        token = secrets.token_urlsafe(32)
        with _writer(self.engine) as conn:
            now = self._now(conn)
            if _row(conn, "SELECT gateway_id FROM gateways WHERE gateway_id=:id", id=gateway_id):
                raise ValueError("gateway already provisioned")
            count = _row(conn, "SELECT count(*) AS n FROM gateways")
            if count is None or int(count["n"]) >= monitoring.MAX_GATEWAYS:
                raise ProtocolError("UNAVAILABLE")
            _execute(
                conn,
                """
                INSERT INTO gateways(gateway_id,credential_digest,generation,enabled)
                VALUES (:id,:digest,1,1)
                """,
                id=gateway_id,
                digest=token_digest(token),
            )
            monitoring.initialize_gateway(conn, gateway_id, self.epoch, now)
            if ordered_samples:
                _execute(
                    conn, "INSERT INTO ordered_gateways(gateway_id) VALUES (:id)", id=gateway_id
                )
            self._advance(conn, now)
        return token

    def rotate(self, gateway_id: str) -> str:
        token = secrets.token_urlsafe(32)
        with _writer(self.engine) as conn:
            now = self._now(conn)
            row = _row(conn, "SELECT enabled FROM gateways WHERE gateway_id=:id", id=gateway_id)
            if row is None or not row["enabled"]:
                raise ValueError("gateway is not enabled")
            _execute(
                conn,
                """
                UPDATE gateways SET credential_digest=:digest,generation=generation+1
                WHERE gateway_id=:id
                """,
                id=gateway_id,
                digest=token_digest(token),
            )
            _execute(conn, "DELETE FROM sessions WHERE gateway_id=:id", id=gateway_id)
            self._advance(conn, now)
        return token

    def revoke(self, gateway_id: str) -> None:
        with _writer(self.engine) as conn:
            now = self._now(conn)
            row = _row(conn, "SELECT gateway_id FROM gateways WHERE gateway_id=:id", id=gateway_id)
            if row is None:
                raise ValueError("unknown gateway")
            _execute(
                conn,
                "UPDATE gateways SET enabled=0,generation=generation+1 WHERE gateway_id=:id",
                id=gateway_id,
            )
            _execute(conn, "DELETE FROM sessions WHERE gateway_id=:id", id=gateway_id)
            _execute(conn, "DELETE FROM component_evidence WHERE gateway_id=:id", id=gateway_id)
            revoke_gateway(conn, gateway_id)
            self._advance(conn, now)

    def open(self, token: str, body: bytes) -> SessionResponse:
        request = parse_wire(SessionRequest, body)
        with _writer(self.engine) as conn:
            now = self._now(conn)
            principal = self._principal(conn, request.gateway_id, token)
            state = open_session(principal, request, self.epoch, now)
            _save_session(conn, state)
            self._advance(conn, now)
        return session_response(state, self.clock())

    def challenge(self, token: str, body: bytes) -> ChallengeResponse:
        request = parse_wire(ChallengeRequest, body)
        with _writer(self.engine) as conn:
            now = self._now(conn)
            principal = self._principal(conn, request.gateway_id, token)
            current = _load_session(conn, request.gateway_id)
            state, challenge = issue_challenge(current, principal, request, self.epoch, now)
            if state is not current:
                _save_session(conn, state)
                self._advance(conn, now)
        return challenge_response(challenge, self.clock())

    def ingest(self, token: str, body: bytes) -> HeartbeatResponse:
        message = parse_wire(Heartbeat, body)
        with _writer(self.engine) as conn:
            now = self._now(conn)
            principal = self._principal(conn, message.gateway_id, token)
            state = _load_session(conn, message.gateway_id)
            receipt = accept_heartbeat(state, principal, self.epoch, now, body)
            if receipt.accepted:
                monitoring.on_heartbeat(conn, message, receipt, self.epoch, now)
                _save_session(conn, receipt.session)
                _execute(
                    conn,
                    """
                    UPDATE gateways SET last_seen_epoch=:epoch,last_seen_ms=:now
                    WHERE gateway_id=:id
                    """,
                    epoch=self.epoch,
                    now=now,
                    id=message.gateway_id,
                )
                final_now = self._now(conn)
                if final_now < now:
                    raise ProtocolError("CLOCK_INVALID")
                if state.challenge is None or final_now >= state.challenge.expires_ms:
                    raise ProtocolError("CHALLENGE_EXPIRED")
                self._advance(conn, final_now)
        # Returned only after successful COMMIT.
        return heartbeat_response(receipt)

    def last_seen(self, gateway_id: str) -> int | None:
        """Internal epoch-scoped read; not a public timestamp or health verdict."""
        with _writer(self.engine) as conn:
            self._now(conn)
            row = _row(
                conn,
                "SELECT last_seen_epoch,last_seen_ms FROM gateways WHERE gateway_id=:id",
                id=gateway_id,
            )
            if row is None or row["last_seen_epoch"] != self.epoch:
                return None
            return int(row["last_seen_ms"])

    def watchdog_tick(self) -> None:
        with _writer(self.engine) as conn:
            now = self._now(conn)
            monitoring.tick(conn, self.epoch, now)
            final_now = self._now(conn)
            if final_now < now:
                raise ProtocolError("CLOCK_INVALID")
            self._advance(conn, final_now)

    def snapshot(self, gateway_id: str) -> monitoring.Snapshot | None:
        """Internal current view; evaluate deadline before returning reachability."""
        with _writer(self.engine) as conn:
            now = self._now(conn)
            current = monitoring.snapshot(conn, gateway_id, self.epoch, now)
            if current is not None:
                monitoring.evaluate_deadline(conn, gateway_id, self.epoch, now)
                current = monitoring.snapshot(conn, gateway_id, self.epoch, now)
            self._advance(conn, now)
            return current

    def check_epoch(self) -> None:
        """Read-only readiness fence, without extending heartbeat or watchdog evidence."""
        try:
            with self.engine.connect() as conn:
                self._now(conn)
        except SQLAlchemyError:
            raise ProtocolError("UNAVAILABLE") from None


    def coverage_gap(self) -> str | None:
        """Aggregate persisted history gaps, not transport readiness or provider receipt."""
        try:
            with self.engine.connect() as conn:
                conn.exec_driver_sql("BEGIN")
                self._now(conn)
                if _row(
                    conn,
                    """
                    SELECT 1 FROM reachability_pressure
                    WHERE outage_id IS NOT NULL OR unrecorded_recoveries>0 LIMIT 1
                    """,
                ):
                    return "reachability_history_gap"
                if _row(conn, "SELECT 1 FROM component_pressure LIMIT 1"):
                    return "component_history_gap"
                return None
        except SQLAlchemyError:
            raise ProtocolError("UNAVAILABLE") from None
