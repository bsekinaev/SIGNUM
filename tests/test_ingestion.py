import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from signum.api import create_app
from signum.ingestion import AdmissionLimit
from signum.settings import Settings
from signum.storage.engine import database_engine, migrate
from signum.storage.store import AdmissionStore

GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
FIXTURE = Path(__file__).resolve().parents[1] / "contracts/v1/fixtures/valid/heartbeat.json"


@pytest.fixture
def local(tmp_path: Path) -> Iterator[tuple[TestClient, str, Path]]:
    path = tmp_path / "signum.sqlite3"
    engine = database_engine(path)
    try:
        migrate(engine)
        token = AdmissionStore.activate(engine).provision(GATEWAY)
    finally:
        engine.dispose()
    app = create_app(Settings(environment="test", enable_local_ingest=True, database_path=path))
    with TestClient(app) as client:
        yield client, token, path


def wire(**fields: object) -> dict[str, object]:
    return dict(schema_version=1, gateway_id=GATEWAY, **fields)


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def test_full_http_roundtrip(local: tuple[TestClient, str, Path]) -> None:
    client, token, _ = local
    assert client.get("/health/ready").json() == {
        "status": "ready",
        "reason": "local_ingestion_only",
    }
    session = client.post("/api/v1/session", json=wire(boot_id=BOOT), headers=headers(token))
    assert session.status_code == 200
    sid = session.json()["session_id"]
    challenge = client.post(
        "/api/v1/challenge", json=wire(session_id=sid, sequence=1), headers=headers(token)
    )
    assert challenge.status_code == 200
    body = json.loads(FIXTURE.read_bytes())
    body.update(session_id=sid, challenge=challenge.json()["challenge"])
    raw = json.dumps(body).encode()
    accepted = client.post("/api/v1/heartbeat", content=raw, headers=headers(token))
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"
    assert accepted.headers["cache-control"] == "no-store"
    duplicate = client.post("/api/v1/heartbeat", content=raw, headers=headers(token))
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "DUPLICATE"
    changed = client.post("/api/v1/heartbeat", content=raw + b" ", headers=headers(token))
    assert changed.status_code == 409
    assert changed.json()["code"] == "SEQUENCE_CONFLICT"


def test_authentication_and_no_redirect(local: tuple[TestClient, str, Path]) -> None:
    client, token, _ = local
    for credential in ("bad", "A" * 43):
        auth = headers(credential)
        result = client.post("/api/v1/session", json=wire(boot_id=BOOT), headers=auth)
        assert result.status_code == 401
        assert result.json() == {"schema_version": 1, "code": "UNAUTHORIZED"}
        assert result.headers["www-authenticate"] == "Bearer"
    response = client.post(
        "/api/v1/session/", json=wire(boot_id=BOOT), headers=headers(token), follow_redirects=False
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("body", "extra", "status_code", "code"),
    [
        (b"x" * 8193, {}, 413, "BODY_SIZE"),
        (b"", {}, 413, "BODY_SIZE"),
        (b"{", {}, 400, "INVALID_BODY"),
        (b"{}", {"Content-Encoding": "gzip"}, 400, "INVALID_BODY"),
        (b"{}", {"Content-Type": "text/plain"}, 400, "INVALID_BODY"),
        (b"{}", {"Content-Length": "1"}, 400, "INVALID_BODY"),
    ],
)
def test_invalid_http_body(
    local: tuple[TestClient, str, Path],
    body: bytes,
    extra: dict[str, str],
    status_code: int,
    code: str,
) -> None:
    client, token, _ = local
    result = client.post("/api/v1/session", content=body, headers=headers(token) | extra)
    assert result.status_code == status_code
    assert result.json() == {"schema_version": 1, "code": code}


def test_streaming_body_limit(local: tuple[TestClient, str, Path]) -> None:
    client, token, _ = local
    result = client.post(
        "/api/v1/session", content=iter([b"a" * 4096, b"b" * 4097]), headers=headers(token)
    )
    assert result.status_code == 413


def test_fenced_runtime_not_ready(local: tuple[TestClient, str, Path]) -> None:
    client, token, path = local
    engine = database_engine(path)
    try:
        AdmissionStore.activate(engine)
        assert client.get("/health/ready").status_code == 503
        response = client.post("/api/v1/session", json=wire(boot_id=BOOT), headers=headers(token))
        assert response.status_code == 503
        assert response.json()["code"] == "UNAVAILABLE"
        assert client.get("/health/live").status_code == 200
    finally:
        engine.dispose()


def test_watchdog_failure_not_ready(local: tuple[TestClient, str, Path]) -> None:
    client, token, _ = local
    cast(FastAPI, client.app).state.runtime.failed = True
    assert client.get("/health/ready").status_code == 503
    response = client.post("/api/v1/session", json=wire(boot_id=BOOT), headers=headers(token))
    assert response.status_code == 503


def test_local_opt_in_required(tmp_path: Path) -> None:
    path = tmp_path / "absent.sqlite3"
    with pytest.raises(ValidationError):
        Settings(environment="production", enable_local_ingest=True, database_path=path)
    with pytest.raises(ValidationError):
        Settings(enable_local_ingest=True, database_path=None)
    app = create_app(Settings(environment="test", enable_local_ingest=True, database_path=path))
    with pytest.raises(RuntimeError, match="initialize database"):
        with TestClient(app):
            pass
    assert not path.exists()


def test_fixed_size_admission_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import signum.ingestion as ingestion

    monkeypatch.setattr(ingestion.time, "monotonic", lambda: 100.0)
    limit = AdmissionLimit()
    for _ in range(ingestion.MAX_ACTIVE):
        assert limit.enter()
    assert not limit.enter()
    for _ in range(ingestion.MAX_ACTIVE):
        limit.leave()
    for _ in range(int(ingestion.BURST) - ingestion.MAX_ACTIVE):
        assert limit.enter()
        limit.leave()
    assert not limit.enter()
