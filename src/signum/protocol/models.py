"""Strict wire types; no network or persistence side effects."""

import json
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_BODY_BYTES = 8192
MAX_COUNTER = 2**53 - 1
MAX_SAMPLE_AGE = 120
GatewayId = Annotated[str, Field(pattern=r"^gw_[0-9a-f]{32}$", min_length=35, max_length=35)]
OpaqueId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$", min_length=32, max_length=32)]
Nonce = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)]
Counter = Annotated[int, Field(ge=0, le=MAX_COUNTER)]
Sequence = Annotated[int, Field(ge=1, le=MAX_COUNTER)]


class ProtocolError(ValueError):
    """Public-safe fixed error code, never include request content."""


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Versioned(WireModel):
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("unsupported schema version")
        return value


class Sample(WireModel):
    sample_id: OpaqueId
    age_seconds: Annotated[int, Field(ge=0, le=MAX_SAMPLE_AGE)]


class KnownObservation(WireModel):
    status: Literal["OK", "DOWN", "DEGRADED", "DISABLED"]
    sample: Sample


class UnknownObservation(WireModel):
    status: Literal["UNKNOWN", "STALE"]


Observation = KnownObservation | UnknownObservation


class Observations(WireModel):
    wan: Observation
    main: Observation
    torrent: Observation
    dns: Observation
    health_core: Observation
    lan_egress: Observation


class SessionRequest(Versioned):
    gateway_id: GatewayId
    boot_id: OpaqueId


class ChallengeRequest(Versioned):
    gateway_id: GatewayId
    session_id: Nonce
    sequence: Sequence


class SessionResponse(Versioned):
    session_id: Nonce
    next_sequence: Literal[1]
    expires_in_ms: Annotated[int, Field(ge=1, le=86_400_000)]

    @field_validator("next_sequence", mode="before")
    @classmethod
    def exact_next_sequence(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("invalid next sequence")
        return value


class ChallengeResponse(Versioned):
    challenge: Nonce
    sequence: Sequence
    expires_in_ms: Annotated[int, Field(ge=1, le=10_000)]


class HeartbeatResponse(Versioned):
    sequence: Sequence
    status: Literal["ACCEPTED", "DUPLICATE"]


ErrorCode = Literal[
    "UNAUTHORIZED",
    "BODY_SIZE",
    "INVALID_BODY",
    "SESSION_FENCED",
    "SESSION_EXPIRED",
    "CLOCK_INVALID",
    "SEQUENCE_INVALID",
    "SEQUENCE_CONFLICT",
    "CHALLENGE_INVALID",
    "CHALLENGE_EXPIRED",
    "UPTIME_REGRESSED",
    "RATE_LIMITED",
    "UNAVAILABLE",
]


class ErrorResponse(Versioned):
    code: ErrorCode


class Heartbeat(Versioned):
    gateway_id: GatewayId
    boot_id: OpaqueId
    session_id: Nonce
    challenge: Nonce
    sequence: Sequence
    gateway_version: Annotated[
        str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$", min_length=1, max_length=32)
    ]
    uptime_seconds: Counter
    observations: Observations

    @model_validator(mode="after")
    def consistent_age(self) -> Self:
        for name in Observations.model_fields:
            observation = getattr(self.observations, name)
            if isinstance(observation, KnownObservation):
                if observation.sample.age_seconds > self.uptime_seconds:
                    raise ValueError("sample predates boot")
        return self


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("INVALID_BODY")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ProtocolError("INVALID_BODY")


def parse_wire[T: WireModel](model: type[T], body: bytes) -> T:
    if not 0 < len(body) <= MAX_BODY_BYTES:
        raise ProtocolError("BODY_SIZE")
    try:
        raw = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        return model.model_validate(raw)
    except (ValueError, RecursionError):
        raise ProtocolError("INVALID_BODY") from None
