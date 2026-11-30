"""Pure admission transitions; the caller must atomically commit returned state.

No HTTP handlers or durable store yet. A state object is never an authorization
source on its own: adapters must load the current gateway record each time.
"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field, replace

from signum.protocol.models import (
    MAX_COUNTER,
    MAX_SAMPLE_AGE,
    ChallengeRequest,
    ChallengeResponse,
    Heartbeat,
    HeartbeatResponse,
    KnownObservation,
    Observations,
    ProtocolError,
    SessionRequest,
    SessionResponse,
    parse_wire,
)

CHALLENGE_TTL_MS = 10_000
SESSION_TTL_MS = 86_400_000
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def token_digest(token: str) -> bytes:
    if TOKEN_PATTERN.fullmatch(token) is None:
        raise ProtocolError("UNAUTHORIZED")
    return hashlib.sha256(token.encode("ascii")).digest()


def new_epoch() -> str:
    return secrets.token_hex(32)


@dataclass(frozen=True)
class Credential:
    gateway_id: str
    generation: int
    digest: bytes = field(repr=False)
    enabled: bool = True


@dataclass(frozen=True)
class Principal:
    gateway_id: str
    generation: int


def authenticate(credential: Credential, gateway_id: str, token: str) -> Principal:
    candidate = token_digest(token)
    if (
        not hmac.compare_digest(credential.digest, candidate)
        or not credential.enabled
        or credential.gateway_id != gateway_id
    ):
        raise ProtocolError("UNAUTHORIZED")
    return Principal(gateway_id, credential.generation)


@dataclass(frozen=True)
class Challenge:
    nonce: str = field(repr=False)
    sequence: int
    issued_ms: int
    expires_ms: int


@dataclass(frozen=True)
class Session:
    gateway_id: str
    boot_id: str
    session_id: str = field(repr=False)
    epoch: str = field(repr=False)
    credential_generation: int
    expires_ms: int
    transition_ms: int
    last_sequence: int = 0
    last_digest: bytes | None = field(default=None, repr=False)
    last_uptime: int | None = None
    challenge: Challenge | None = field(default=None, repr=False)


@dataclass(frozen=True)
class FreshSample:
    component: str
    sample_id: str
    status: str
    # Server-monotonic expiry; never a wall timestamp or a new sample identity.
    expires_ms: int


@dataclass(frozen=True)
class Receipt:
    session: Session
    accepted: bool
    accepted_at_ms: int | None
    samples: tuple[FreshSample, ...] = ()

    @property
    def sample_ids(self) -> tuple[tuple[str, str], ...]:
        return tuple((sample.component, sample.sample_id) for sample in self.samples)


def open_session(principal: Principal, request: SessionRequest, epoch: str, now_ms: int) -> Session:
    if principal.gateway_id != request.gateway_id:
        raise ProtocolError("UNAUTHORIZED")
    if now_ms < 0:
        raise ProtocolError("CLOCK_INVALID")
    return Session(
        gateway_id=principal.gateway_id,
        boot_id=request.boot_id,
        session_id=secrets.token_hex(32),
        epoch=epoch,
        credential_generation=principal.generation,
        expires_ms=now_ms + SESSION_TTL_MS,
        transition_ms=now_ms,
    )


def _check(state: Session, principal: Principal, epoch: str, now_ms: int, session_id: str) -> None:
    if (
        principal.gateway_id != state.gateway_id
        or principal.generation != state.credential_generation
        or state.epoch != epoch
        or not hmac.compare_digest(state.session_id, session_id)
    ):
        raise ProtocolError("SESSION_FENCED")
    if now_ms < state.transition_ms:
        raise ProtocolError("CLOCK_INVALID")
    if now_ms >= state.expires_ms:
        raise ProtocolError("SESSION_EXPIRED")


def issue_challenge(
    state: Session,
    principal: Principal,
    request: ChallengeRequest,
    epoch: str,
    now_ms: int,
) -> tuple[Session, Challenge]:
    _check(state, principal, epoch, now_ms, request.session_id)
    if request.gateway_id != state.gateway_id:
        raise ProtocolError("UNAUTHORIZED")
    if state.last_sequence >= MAX_COUNTER or request.sequence != state.last_sequence + 1:
        raise ProtocolError("SEQUENCE_INVALID")
    existing = state.challenge
    if existing is not None and now_ms < existing.expires_ms:
        return state, existing
    challenge = Challenge(
        nonce=secrets.token_hex(32),
        sequence=request.sequence,
        issued_ms=now_ms,
        expires_ms=min(now_ms + CHALLENGE_TTL_MS, state.expires_ms),
    )
    return replace(state, challenge=challenge, transition_ms=now_ms), challenge


def accept_heartbeat(
    state: Session, principal: Principal, epoch: str, now_ms: int, body: bytes
) -> Receipt:
    heartbeat = parse_wire(Heartbeat, body)
    _check(state, principal, epoch, now_ms, heartbeat.session_id)
    if heartbeat.gateway_id != state.gateway_id or heartbeat.boot_id != state.boot_id:
        raise ProtocolError("SESSION_FENCED")
    digest = hashlib.sha256(body).digest()
    if heartbeat.sequence == state.last_sequence:
        if state.last_digest is not None and hmac.compare_digest(state.last_digest, digest):
            return Receipt(state, False, None)
        raise ProtocolError("SEQUENCE_CONFLICT")
    if heartbeat.sequence != state.last_sequence + 1:
        raise ProtocolError("SEQUENCE_INVALID")
    challenge = state.challenge
    if challenge is None or not hmac.compare_digest(challenge.nonce, heartbeat.challenge):
        raise ProtocolError("CHALLENGE_INVALID")
    if challenge.sequence != heartbeat.sequence:
        raise ProtocolError("CHALLENGE_INVALID")
    if now_ms >= challenge.expires_ms:
        raise ProtocolError("CHALLENGE_EXPIRED")
    if state.last_uptime is not None and heartbeat.uptime_seconds < state.last_uptime:
        raise ProtocolError("UPTIME_REGRESSED")

    # Conservative bound: the honest agent serializes a fresh snapshot after
    # receiving the challenge. Transport/processing can only increase its age.
    elapsed_ms = now_ms - challenge.issued_ms
    samples: list[FreshSample] = []
    for name in Observations.model_fields:
        observation = getattr(heartbeat.observations, name)
        if isinstance(observation, KnownObservation):
            age_ms = observation.sample.age_seconds * 1000 + 999 + elapsed_ms
            if age_ms <= MAX_SAMPLE_AGE * 1000:
                samples.append(
                    FreshSample(
                        component=name,
                        sample_id=observation.sample.sample_id,
                        status=observation.status,
                        expires_ms=now_ms + MAX_SAMPLE_AGE * 1000 - age_ms,
                    )
                )
    accepted = replace(
        state,
        last_sequence=heartbeat.sequence,
        last_digest=digest,
        last_uptime=heartbeat.uptime_seconds,
        challenge=None,
        transition_ms=now_ms,
    )
    # Only accepted=True authorizes updating external last_seen. A duplicate
    # never updates last_seen, observations, incidents or notification outbox.
    return Receipt(accepted, True, now_ms, tuple(samples))


def session_response(state: Session, now_ms: int) -> SessionResponse:
    remaining = state.expires_ms - now_ms
    if now_ms < state.transition_ms or remaining > SESSION_TTL_MS:
        raise ProtocolError("CLOCK_INVALID")
    if remaining <= 0:
        raise ProtocolError("SESSION_EXPIRED")
    if state.last_sequence != 0:
        raise ProtocolError("SEQUENCE_INVALID")
    return SessionResponse(
        schema_version=1, session_id=state.session_id, next_sequence=1, expires_in_ms=remaining
    )


def challenge_response(challenge: Challenge, now_ms: int) -> ChallengeResponse:
    if now_ms < challenge.issued_ms:
        raise ProtocolError("CLOCK_INVALID")
    remaining = challenge.expires_ms - now_ms
    if remaining <= 0:
        raise ProtocolError("CHALLENGE_EXPIRED")
    return ChallengeResponse(
        schema_version=1,
        challenge=challenge.nonce,
        sequence=challenge.sequence,
        expires_in_ms=remaining,
    )


def heartbeat_response(receipt: Receipt) -> HeartbeatResponse:
    # Adapter may serialize/send this only AFTER the durable transaction commits.
    return HeartbeatResponse(
        schema_version=1,
        sequence=receipt.session.last_sequence,
        status="ACCEPTED" if receipt.accepted else "DUPLICATE",
    )
