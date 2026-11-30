import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from signum.api import create_app
from signum.cli import main
from signum.settings import Settings


def test_liveness_only() -> None:
    with TestClient(create_app(Settings(environment="test"))) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "scope": "api_process"}
    assert response.headers["cache-control"] == "no-store"


def test_readiness_fail_closed() -> None:
    with TestClient(create_app(Settings(environment="test"))) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "reason": "monitoring_not_implemented",
    }
    assert response.headers["cache-control"] == "no-store"


def test_prod_has_no_public_docs_or_ingest() -> None:
    with TestClient(create_app(Settings(environment="production"))) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.post("/api/v1/heartbeat", json={}).status_code == 404


def test_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNUM_ENVIRONMENT", "test")
    assert Settings().environment == "test"
    monkeypatch.setenv("SIGNUM_ENVIRONMENT", "invalid")
    with pytest.raises(ValidationError):
        Settings()


def test_cli_check_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNUM_ENVIRONMENT", "test")
    assert main(["check-config"]) == 0


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "0.1.0.dev0"
