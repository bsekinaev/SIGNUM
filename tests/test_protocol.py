import json
from pathlib import Path

import pytest

from signum.protocol.admission import (
    CHALLENGE_TTL_MS,
    SESSION_TTL_MS,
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
    ErrorResponse,
    Heartbeat,
    HeartbeatResponse,
    ProtocolError,
    SessionRequest,
    SessionResponse,
    WireModel,
    parse_wire,
)

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "v1"
VALID = (CONTRACT / "fixtures" / "valid" / "heartbeat.json").read_bytes()
GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
TOKEN = "A" * 43


def test_schema_matches_models() -> None:
    models: list[tuple[str, type[WireModel]]] = [
        ("heartbeat", Heartbeat),
        ("session", SessionRequest),
        ("challenge", ChallengeRequest),
        ("session-response", SessionResponse),
        ("challenge-response", ChallengeResponse),
        ("heartbeat-response", HeartbeatResponse),
        ("error-response", ErrorResponse),
    ]
    for name, model in models:
        expected = model.model_json_schema()
        expected["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        assert json.loads((CONTRACT / f"{name}.schema.json").read_bytes()) == expected


def test_valid_fixture() -> None:
    message = parse_wire(Heartbeat, VALID)
    assert message.observations.lan_egress.status == "UNKNOWN"
    assert message.sequence == 1


@pytest.mark.parametrize(
    "name",
    ["missing_sample", "extra_private_field", "bad_version", "sample_predates_boot"],
)
def test_invalid_fixtures(name: str) -> None:
    body = (CONTRACT / "fixtures" / "invalid" / f"{name}.json").read_bytes()
    with pytest.raises(ProtocolError, match="^INVALID_BODY$"):
        parse_wire(Heartbeat, body)


@pytest.mark.parametrize(
    "body",
    [
        VALID.replace(b'"schema_version": 1', b'"schema_version": true'),
        VALID.replace(b'"schema_version": 1', b'"schema_version": 1.0'),
        VALID.replace(b'"sequence": 1', b'"sequence": "1"'),
        VALID.replace(b'"sequence": 1', b'"sequence": 1, "sequence": 2'),
        VALID.replace(b'"sequence": 1', b'"sequence": NaN'),
        b"\xff",
    ],
)
def test_strict_json(body: bytes) -> None:
    with pytest.raises(ProtocolError, match="^INVALID_BODY$"):
        parse_wire(Heartbeat, body)


@pytest.mark.parametrize("body", [b"", b" " * 8193])
def test_body_limit(body: bytes) -> None:
    with pytest.raises(ProtocolError, match="^BODY_SIZE$"):
        parse_wire(Heartbeat, body)


def principal() -> Principal:
    return authenticate(Credential(GATEWAY, 1, token_digest(TOKEN)), GATEWAY, TOKEN)


def setup_session() -> tuple[Principal, str, Session]:
    p = principal()
    epoch = new_epoch()
    request = SessionRequest(schema_version=1, gateway_id=GATEWAY, boot_id=BOOT)
    return p, epoch, open_session(p, request, epoch, 0)


def challenge_for(
    state: Session, p: Principal, epoch: str, sequence: int, now: int
) -> tuple[Session, Challenge]:
    request = ChallengeRequest(
        schema_version=1,
        gateway_id=state.gateway_id,
        session_id=state.session_id,
        sequence=sequence,
    )
    return issue_challenge(state, p, request, epoch, now)


def body_for(state: Session, challenge: Challenge, **changes: object) -> bytes:
    payload: dict[str, object] = json.loads(VALID)
    payload.update(
        session_id=state.session_id, challenge=challenge.nonce, sequence=challenge.sequence
    )
    payload.update(changes)
    return json.dumps(payload).encode("utf-8")


def test_authentication_and_scope() -> None:
    record = Credential(GATEWAY, 1, token_digest(TOKEN))
    for gateway, token in [(GATEWAY, "B" * 43), ("gw_" + "b" * 32, TOKEN), (GATEWAY, "bad")]:
        with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
            authenticate(record, gateway, token)
    with pytest.raises(ProtocolError, match="^UNAUTHORIZED$"):
        authenticate(Credential(GATEWAY, 1, record.digest, False), GATEWAY, TOKEN)


def test_ack_loss_and_conflicting_sequence() -> None:
    p, epoch, state = setup_session()
    state, c = challenge_for(state, p, epoch, 1, 10)
    unchanged, same = challenge_for(state, p, epoch, 1, 20)
    assert unchanged is state and same == c
    body = body_for(state, c)
    first = accept_heartbeat(state, p, epoch, 30, body)
    assert first.accepted and first.accepted_at_ms == 30
    assert first.session.challenge is None
    assert len(first.sample_ids) == 5
    duplicate = accept_heartbeat(first.session, p, epoch, 100_000, body)
    assert not duplicate.accepted and duplicate.accepted_at_ms is None
    assert duplicate.session is first.session and not duplicate.sample_ids
    with pytest.raises(ProtocolError, match="^SEQUENCE_CONFLICT$"):
        accept_heartbeat(first.session, p, epoch, 100_000, body + b" ")


def test_expired_unseen_heartbeat_and_renewal() -> None:
    p, epoch, state = setup_session()
    state, old = challenge_for(state, p, epoch, 1, 0)
    body = body_for(state, old)
    with pytest.raises(ProtocolError, match="^CHALLENGE_EXPIRED$"):
        accept_heartbeat(state, p, epoch, CHALLENGE_TTL_MS, body)
    state, fresh = challenge_for(state, p, epoch, 1, CHALLENGE_TTL_MS)
    assert old.nonce != fresh.nonce
    with pytest.raises(ProtocolError, match="^CHALLENGE_INVALID$"):
        accept_heartbeat(state, p, epoch, CHALLENGE_TTL_MS + 1, body)
    assert accept_heartbeat(state, p, epoch, CHALLENGE_TTL_MS + 2, body_for(state, fresh)).accepted


def test_session_fencing_rotation_restart_and_clock() -> None:
    p, epoch, state = setup_session()
    state, c = challenge_for(state, p, epoch, 1, 50)
    body = body_for(state, c)
    request = SessionRequest(schema_version=1, gateway_id=GATEWAY, boot_id=BOOT)
    replacement = open_session(p, request, epoch, 60)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        accept_heartbeat(replacement, p, epoch, 60, body)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        accept_heartbeat(state, Principal(GATEWAY, 2), epoch, 60, body)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        accept_heartbeat(state, p, new_epoch(), 60, body)
    with pytest.raises(ProtocolError, match="^CLOCK_INVALID$"):
        accept_heartbeat(state, p, epoch, 49, body)
    with pytest.raises(ProtocolError, match="^SESSION_EXPIRED$"):
        accept_heartbeat(state, p, epoch, SESSION_TTL_MS, body)


def test_out_of_order_and_boot_mismatch() -> None:
    p, epoch, state = setup_session()
    with pytest.raises(ProtocolError, match="^SEQUENCE_INVALID$"):
        challenge_for(state, p, epoch, 2, 0)
    state, c = challenge_for(state, p, epoch, 1, 0)
    with pytest.raises(ProtocolError, match="^SESSION_FENCED$"):
        accept_heartbeat(state, p, epoch, 1, body_for(state, c, boot_id="e" * 32))
    with pytest.raises(ProtocolError, match="^SEQUENCE_INVALID$"):
        accept_heartbeat(state, p, epoch, 1, body_for(state, c, sequence=2))


def test_uptime_and_distinct_sample_identity() -> None:
    p, epoch, state = setup_session()
    state, c = challenge_for(state, p, epoch, 1, 0)
    first = accept_heartbeat(state, p, epoch, 1, body_for(state, c))
    state, c = challenge_for(first.session, p, epoch, 2, 30_000)
    with pytest.raises(ProtocolError, match="^UPTIME_REGRESSED$"):
        accept_heartbeat(state, p, epoch, 30_001, body_for(state, c, uptime_seconds=299))
    second = accept_heartbeat(state, p, epoch, 30_001, body_for(state, c, uptime_seconds=330))
    assert second.accepted and first.sample_ids == second.sample_ids


def test_transport_age_budget() -> None:
    p, epoch, state = setup_session()
    state, c = challenge_for(state, p, epoch, 1, 0)
    payload = json.loads(body_for(state, c))
    payload["observations"]["wan"]["sample"]["age_seconds"] = 119
    receipt = accept_heartbeat(state, p, epoch, 1001, json.dumps(payload).encode("utf-8"))
    assert receipt.accepted
    assert "wan" not in dict(receipt.sample_ids)


def test_response_ttl_not_extended_by_retry() -> None:
    p, epoch, state = setup_session()
    assert session_response(state, 1).expires_in_ms == SESSION_TTL_MS - 1
    state, challenge = challenge_for(state, p, epoch, 1, 0)
    unchanged, same = challenge_for(state, p, epoch, 1, 1000)
    assert unchanged is state
    assert challenge_response(same, 1000).expires_in_ms == CHALLENGE_TTL_MS - 1000
    with pytest.raises(ProtocolError, match="^CHALLENGE_EXPIRED$"):
        challenge_response(challenge, CHALLENGE_TTL_MS)


def test_challenge_capped_at_session_expiry() -> None:
    p, epoch, state = setup_session()
    now = SESSION_TTL_MS - 2
    state, challenge = challenge_for(state, p, epoch, 1, now)
    assert challenge_response(challenge, now).expires_in_ms == 2
    with pytest.raises(ProtocolError, match="^SESSION_EXPIRED$"):
        accept_heartbeat(state, p, epoch, SESSION_TTL_MS, body_for(state, challenge))


def test_duplicate_preserves_next_challenge() -> None:
    p, epoch, state = setup_session()
    state, first = challenge_for(state, p, epoch, 1, 0)
    body = body_for(state, first)
    receipt = accept_heartbeat(state, p, epoch, 1, body)
    assert heartbeat_response(receipt).status == "ACCEPTED"
    state, second = challenge_for(receipt.session, p, epoch, 2, 30_000)
    duplicate = accept_heartbeat(state, p, epoch, 30_001, body)
    assert heartbeat_response(duplicate).status == "DUPLICATE"
    assert duplicate.session is state and duplicate.session.challenge is second
    assert duplicate.accepted_at_ms is None and not duplicate.samples
    assert accept_heartbeat(state, p, epoch, 30_002, body_for(state, second)).accepted


def test_sample_expiry_is_conservative() -> None:
    p, epoch, state = setup_session()
    state, challenge = challenge_for(state, p, epoch, 1, 10)
    receipt = accept_heartbeat(state, p, epoch, 1010, body_for(state, challenge))
    wan = next(sample for sample in receipt.samples if sample.component == "wan")
    assert wan.status == "OK"
    assert wan.expires_ms == 117_011


@pytest.mark.parametrize(
    ("filename", "model"),
    [
        ("session-response", SessionResponse),
        ("challenge-response", ChallengeResponse),
        ("heartbeat-response", HeartbeatResponse),
        ("error-response", ErrorResponse),
    ],
)
def test_response_fixtures(filename: str, model: type[WireModel]) -> None:
    body = (CONTRACT / "fixtures" / "valid" / f"{filename}.json").read_bytes()
    parsed = parse_wire(model, body)
    assert parsed.model_dump() == json.loads(body)
    injected = json.loads(body)
    injected["command"] = "forbidden"
    with pytest.raises(ProtocolError, match="^INVALID_BODY$"):
        parse_wire(model, json.dumps(injected).encode())


@pytest.mark.parametrize("value", [True, 1.0, "1", 2])
def test_session_response_strict_next_sequence(value: object) -> None:
    payload = {
        "schema_version": 1,
        "session_id": "c" * 64,
        "next_sequence": value,
        "expires_in_ms": 1,
    }
    with pytest.raises(ProtocolError, match="^INVALID_BODY$"):
        parse_wire(SessionResponse, json.dumps(payload).encode())
