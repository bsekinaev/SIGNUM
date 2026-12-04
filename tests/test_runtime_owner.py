import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from signum.api import create_app
from signum.cli import main
from signum.settings import Settings
from signum.storage.delivery import Lease, Result
from signum.storage.engine import database_engine, migrate
from signum.storage.owner import DatabaseOwner
from signum.storage.store import AdmissionStore

GATEWAY = "gw_" + "a" * 32


class LocalProvider:
    def deliver(self, lease: Lease) -> Result:
        return Result("ACCEPTED")


def test_owner_exclusion(tmp_path: Path) -> None:
    db = tmp_path / "signum.sqlite3"
    owner = DatabaseOwner.acquire(db)
    try:
        with pytest.raises(RuntimeError, match="owner unavailable"):
            DatabaseOwner.acquire(db)
        with pytest.raises(RuntimeError, match="owner unavailable"):
            main(["init-db", str(db)])
        assert not db.exists()
    finally:
        owner.close()
    DatabaseOwner.acquire(db).close()


def test_explicit_delivery_configuration(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(telegram_secret_file=tmp_path / "token.json")
    with pytest.raises(ValidationError):
        Settings(
            environment="production",
            enable_local_ingest=True,
            database_path=tmp_path / "db",
        )
    with pytest.raises(ValueError, match="isolated test"):
        create_app(Settings(), test_providers={"email": LocalProvider()})


def test_runtime_delivery_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "signum.sqlite3"
    engine = database_engine(db)
    try:
        migrate(engine)
        token = AdmissionStore.activate(engine).provision(GATEWAY)
    finally:
        engine.dispose()
    settings = Settings(environment="test", enable_local_ingest=True, database_path=db)
    app = create_app(settings, test_providers={"email": LocalProvider()})
    with TestClient(app) as client:
        deadline = time.monotonic() + 10
        while client.get("/health/ready").status_code != 200:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert client.get("/health/ready").json()["reason"] == "local_delivery_enabled"
        with pytest.raises(RuntimeError, match="owner unavailable"):
            with TestClient(create_app(settings)):
                pass
        runtime = app.state.runtime
        assert runtime.delivery is not None
        assert runtime.delivery.stop()
        assert client.get("/health/ready").json()["reason"] == "delivery_unavailable"
        response = client.post(
            "/api/v1/session",
            json={"schema_version": 1, "gateway_id": GATEWAY, "boot_id": "b" * 32},
            headers={"Authorization": "Bearer " + token},
        )
        assert response.status_code == 200
    DatabaseOwner.acquire(db).close()
