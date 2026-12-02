import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest

from signum.providers.secrets import load_email, load_telegram
from signum.providers.supervisor import SupervisedProvider
from signum.storage.delivery import DeliveryQueue, Lease, Result
from signum.storage.delivery_health import ChannelLoop, queue_health
from signum.storage.delivery_lifecycle import DeliveryLifecycle
from signum.storage.engine import database_engine, migrate
from signum.storage.store import AdmissionStore
from signum.storage.worker import ProviderFatalError

GATEWAY = "gw_" + "a" * 32
LEASE = Lease(
    outbox_id=1,
    token="synthetic",
    channel="email",
    gateway_id=GATEWAY,
    category="REACHABILITY_LOST",
    episode_id="b" * 32,
    kind="OPEN",
    attempt_no=1,
)


@dataclass
class SyntheticProvider:
    mode: str

    def deliver(self, lease: Lease) -> Result:
        if self.mode == "hang":
            time.sleep(60)
        if self.mode == "crash":
            os._exit(17)
        if self.mode == "error":
            raise RuntimeError("synthetic")
        return Result("ACCEPTED")


@pytest.mark.parametrize(
    ("mode", "outcome"),
    [("ok", "ACCEPTED"), ("crash", "UNKNOWN"), ("error", "UNKNOWN")],
)
def test_supervised_child(mode: str, outcome: str) -> None:
    provider = SupervisedProvider(SyntheticProvider(mode))
    assert provider.deliver(LEASE).outcome == outcome


def test_supervised_deadline() -> None:
    provider = SupervisedProvider(SyntheticProvider("hang"), deadline_seconds=0.5)
    start = time.monotonic()
    assert provider.deliver(LEASE).outcome == "UNKNOWN"
    assert time.monotonic() - start < 10


@pytest.mark.skipif(os.name != "posix", reason="POSIX secret file permissions")
def test_secret_files(tmp_path: Path) -> None:
    path = tmp_path / "provider.json"
    token = "123:" + "a" * 32
    path.write_text(json.dumps({"token": token, "chat_id": "-123"}), encoding="utf-8")
    path.chmod(0o600)
    config = load_telegram(path)
    assert config.token == token
    assert token not in repr(config)
    path.chmod(0o644)
    with pytest.raises(ValueError, match="protected provider"):
        load_telegram(path)
    path.chmod(0o400)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="protected provider"):
        load_telegram(link)
    path.chmod(0o600)
    path.write_text('{"token":"x","token":"y","chat_id":"1"}', encoding="utf-8")
    with pytest.raises(ValueError, match="protected provider"):
        load_telegram(path)
    path.write_bytes(b"x" * 4097)
    with pytest.raises(ValueError, match="protected provider"):
        load_telegram(path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX secret file permissions")
def test_email_secret_file(tmp_path: Path) -> None:
    path = tmp_path / "email.json"
    data: dict[str, object] = {
        "host": "smtp.example.invalid",
        "port": 465,
        "username": "synthetic-user",
        "password": "synthetic-password",
        "sender": "sender@example.invalid",
        "recipient": "receiver@example.invalid",
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    config = load_email(path)
    assert config.port == 465
    assert config.password not in repr(config)
    data["port"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid SMTP"):
        load_email(path)


@pytest.mark.skipif(os.name == "posix", reason="non-POSIX fail-closed check")
def test_secret_files_unsupported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="POSIX"):
        load_telegram(tmp_path / "secret.json")


class Clock:
    now = 100

    def __call__(self) -> int:
        return self.now


def test_queue_health_and_channel_progress(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "health.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        store.provision(GATEWAY)
        clock.now += 100_000
        store.watchdog_tick()
        queue = DeliveryQueue(store)
        assert queue_health(store, "email").pending == 1
        lease = queue.claim("email")
        assert lease is not None
        assert queue_health(store, "email").inflight == 1
        clock.now += 60_000
        assert queue_health(store, "email").expired_or_unfenced == 1
        assert queue.claim("email") is None
        assert queue_health(store, "email").pending == 1
        clock.now += 15_000
        stop = Event()

        class StopProvider:
            def deliver(self, lease: Lease) -> Result:
                stop.set()
                return Result("ACCEPTED")

        loop = ChannelLoop(queue, "email", StopProvider())
        assert not loop.progress().recent
        loop.run(stop)
        assert not loop.progress().running and not loop.progress().failed
        assert queue_health(store, "email").accepted == 1
        assert queue_health(store, "telegram").pending == 1
    finally:
        engine.dispose()


def test_fatal_channel_cannot_restart(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "fatal.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        store.provision(GATEWAY)
        clock.now += 100_000
        store.watchdog_tick()
        queue = DeliveryQueue(store)

        class FatalProvider:
            def deliver(self, lease: Lease) -> Result:
                raise ProviderFatalError("synthetic unreaped child")

        loop = ChannelLoop(queue, "email", FatalProvider())
        with pytest.raises(RuntimeError, match="delivery loop failed"):
            loop.run(Event())
        assert loop.progress().failed
        assert queue_health(store, "email").inflight == 1
        with pytest.raises(RuntimeError, match="operator intervention"):
            loop.run(Event())
        assert queue_health(store, "telegram").pending == 1
    finally:
        engine.dispose()


def test_independent_lifecycle_and_bounded_stop(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "lifecycle.sqlite3")
    release = Event()
    entered = Event()
    email_sent = Event()
    lifecycle: DeliveryLifecycle | None = None
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        store.provision(GATEWAY)
        clock.now += 100_000
        store.watchdog_tick()

        class BlockedProvider:
            def deliver(self, lease: Lease) -> Result:
                entered.set()
                if not release.wait(15):
                    return Result("UNKNOWN")
                return Result("ACCEPTED")

        class IndependentProvider:
            def deliver(self, lease: Lease) -> Result:
                email_sent.set()
                return Result("ACCEPTED")

        lifecycle = DeliveryLifecycle(
            DeliveryQueue(store),
            {"telegram": BlockedProvider(), "email": IndependentProvider()},
        )
        lifecycle.start()
        assert entered.wait(10)
        assert email_sent.wait(10)
        assert not lifecycle.stop(timeout_seconds=0)
        release.set()
        assert lifecycle.stop(timeout_seconds=10)
        assert queue_health(store, "email").accepted == 1
        assert queue_health(store, "telegram").accepted == 1
        assert all(not progress.running for progress in lifecycle.progress().values())
        with pytest.raises(RuntimeError, match="single use"):
            lifecycle.start()
    finally:
        release.set()
        if lifecycle is not None:
            assert lifecycle.stop(timeout_seconds=20)
        engine.dispose()


def test_queue_health_schedule_age(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "overdue.sqlite3")
    try:
        migrate(engine)
        clock = Clock()
        store = AdmissionStore.activate(engine, clock)
        store.provision(GATEWAY)
        clock.now += 100_000
        store.watchdog_tick()
        health = queue_health(store, "email")
        assert (health.due, health.overdue, health.unknown_schedule_age) == (1, 0, 0)
        clock.now += 60_000
        assert queue_health(store, "email").overdue == 1
        queue = DeliveryQueue(store)
        lease = queue.claim("email")
        assert lease is not None
        assert queue.finish(lease, Result("RETRY", 90_000))
        assert queue_health(store, "email").due == 0
        clock.now += 90_000
        assert queue_health(store, "email").due == 1
        assert queue_health(store, "email").overdue == 0
        replacement = AdmissionStore.activate(engine, clock)
        health = queue_health(replacement, "email")
        assert health.due == 0 and health.unknown_schedule_age == 1
        assert queue_health(replacement, "telegram").unknown_schedule_age == 1
    finally:
        engine.dispose()
