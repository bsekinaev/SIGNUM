"""Black-box process/socket qualification. No TestClient, fake clock or provider traffic."""

import http.client
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
GATEWAY = "gw_" + "a" * 32
BOOT = "b" * 32
PORT = 8000
NAMES = ("wan", "main", "torrent", "dns", "health_core", "lan_egress")


def report(case: str, **values: object) -> None:
    print(json.dumps({"case": case, "result": "PASS", **values}), flush=True)


class Lab:
    def __init__(self, path: Path) -> None:
        self.db = path / "lab.sqlite3"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("SIGNUM_")}
        self.env.update(SIGNUM_ENVIRONMENT="test", SIGNUM_DATABASE_PATH=str(self.db))
        self.proc: subprocess.Popen[bytes] | None = None
        self.token = ""
        self.start_time = time.monotonic()
        self.ready_reason = "local_ingestion_only"
        self.server_args = ["-m", "signum", "serve"]
        self.isolate_process_group = False
        self.extra_failures = False

    def cli(self, *args: str) -> str:
        result = subprocess.run(
            [sys.executable, "-m", "signum", *args],
            env=self.env,
            cwd=ROOT,
            capture_output=True,
            timeout=30,
            check=True,
        )
        return result.stdout.decode().strip()

    def setup(self) -> None:
        self.cli("init-db", str(self.db))
        self.token = self.cli("provision", str(self.db), GATEWAY)
        assert len(self.token) == 43

    def request(
        self, path: str, body: bytes | None = None, *, token: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        try:
            headers = {}
            if body is not None:
                headers = {
                    "Authorization": "Bearer " + (self.token if token is None else token),
                    "Content-Type": "application/json",
                }
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(8193)
            assert len(raw) <= 8192
            return response.status, json.loads(raw)
        finally:
            conn.close()

    def launch(self) -> None:
        assert self.proc is None
        # The dedicated CI runner owns loopback; refuse to touch an existing listener.
        probe = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1)
        try:
            probe.connect()
        except ConnectionRefusedError:
            pass
        else:
            raise RuntimeError("loopback port already occupied")
        finally:
            probe.close()
        self.proc = subprocess.Popen(
            [sys.executable, *self.server_args],
            cwd=ROOT,
            env=self.env | {"SIGNUM_ENABLE_LOCAL_INGEST": "true"},
            start_new_session=self.isolate_process_group,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert self.proc.poll() is None, "server exited during startup"
            try:
                status, body = self.request("/health/ready")
                if status == 200 and body.get("reason") == self.ready_reason:
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.25)
        raise AssertionError("server did not become ready")

    def kill(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                if self.isolate_process_group:
                    assert sys.platform == "linux"
                    assert os.getpgid(self.proc.pid) == self.proc.pid
                    os.killpg(self.proc.pid, signal.SIGKILL)
                else:
                    self.proc.kill()
            self.proc.wait(timeout=10)
            self.proc = None

    def query(self, statement: str) -> list[tuple[Any, ...]]:
        # Independently inspect committed storage, never mutate its contents.
        with closing(sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(statement).fetchall()

    def post(self, operation: str, payload: dict[str, Any], status: int = 200) -> dict[str, Any]:
        actual, result = self.request("/api/v1/" + operation, json.dumps(payload).encode())
        assert actual == status, (operation, actual, status)
        return result

    def session(self) -> str:
        response = self.post(
            "session", {"schema_version": 1, "gateway_id": GATEWAY, "boot_id": BOOT}
        )
        return str(response["session_id"])

    def beat(
        self,
        sid: str,
        seq: int,
        sample: int | None,
        vpn: str = "DOWN",
        *,
        main: str | None = None,
        torrent: str | None = None,
    ) -> bytes:
        challenge = self.post(
            "challenge",
            {"schema_version": 1, "gateway_id": GATEWAY, "session_id": sid, "sequence": seq},
        )
        observations: dict[str, Any] = {name: {"status": "UNKNOWN"} for name in NAMES}
        if sample is not None:
            for i, name in enumerate(NAMES[:5] if self.extra_failures else NAMES[:4]):
                state = vpn if name in ("main", "torrent") else "OK"
                if self.extra_failures and name in ("dns", "health_core"):
                    state = vpn
                if name == "main" and main is not None:
                    state = main
                if name == "torrent" and torrent is not None:
                    state = torrent
                observations[name] = {
                    "status": state,
                    "sample": {"sample_id": f"{sample * 16 + i:032x}", "age_seconds": 0},
                }
        body = json.dumps(
            {
                "schema_version": 1,
                "gateway_id": GATEWAY,
                "boot_id": BOOT,
                "session_id": sid,
                "challenge": challenge["challenge"],
                "sequence": seq,
                "gateway_version": "1.0.0-rc.3",
                "uptime_seconds": 300 + int(time.monotonic() - self.start_time),
                "observations": observations,
            }
        ).encode()
        assert self.request("/api/v1/heartbeat", body) == (
            200,
            {"schema_version": 1, "sequence": seq, "status": "ACCEPTED"},
        )
        return body

    def active(self) -> set[str]:
        return {
            str(row[0]) for row in self.query("SELECT category FROM incidents WHERE state='OPEN'")
        }

    def wait_state(self, expected: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert self.proc is not None and self.proc.poll() is None
            if self.query("SELECT state FROM reachability") == [(expected,)]:
                return
            time.sleep(0.5)
        raise AssertionError(f"reachability did not become {expected}")


def run(lab: Lab) -> None:
    lab.setup()
    lab.launch()
    report("E2E-01", boundary="real CLI migration, provision, Uvicorn TCP startup")
    assert lab.request("/api/v1/session", b"{}", token="bad")[0] == 401
    assert lab.request("/api/v1/session", b"x" * 8193)[0] == 413
    assert lab.request("/api/v1/session", b"{")[0] == 400
    assert lab.query("SELECT last_seen_ms FROM gateways") == [(None,)]
    report("E2E-02", boundary="real HTTP rejection without liveness")
    sid = lab.session()
    first = lab.beat(sid, 1, 1)
    before = lab.query("SELECT last_seen_ms FROM gateways")
    assert lab.request("/api/v1/heartbeat", first)[1]["status"] == "DUPLICATE"
    assert lab.query("SELECT last_seen_ms FROM gateways") == before
    assert lab.request("/api/v1/heartbeat", first + b" ")[0] == 409
    report("E2E-03", boundary="exact replay and conflict over TCP")
    for seq, sample in ((2, 1), (3, 2), (4, 3)):
        time.sleep(1.2)
        lab.beat(sid, seq, sample)
        if seq < 4:
            assert not lab.active()
    assert lab.active() == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN", "BOTH_VPN_DOWN"}
    assert lab.query("SELECT count(*) FROM notification_outbox") == [(4,)]
    report("E2E-04", boundary="distinct samples to committed component incidents/outbox")
    for seq, sample in ((5, 4), (6, 5)):
        time.sleep(1.2)
        lab.beat(sid, seq, sample, "OK")
        if seq == 5:
            assert len(lab.active()) == 3
    assert not lab.active()
    assert lab.query(
        "SELECT state,count(*) FROM notification_outbox GROUP BY state ORDER BY state"
    ) == [("COALESCED", 6), ("QUEUED", 2)]
    report("E2E-05", boundary="recovery and stale OPEN coalescing")
    last_seen = int(lab.query("SELECT last_seen_ms FROM gateways")[0][0])
    # No HTTP heartbeats or store calls: the real independent watchdog must do all work.
    lab.wait_state("SUSPECT", 70)
    lab.wait_state("LOST", 50)
    detected = int(lab.query("SELECT observed_ms FROM reachability_events WHERE kind='LOST'")[0][0])
    delay = detected - last_seen
    assert 100_000 <= delay <= 105_000, delay
    assert lab.active() == {"REACHABILITY_LOST"}
    outage = lab.query("SELECT outage_id FROM reachability")[0][0]
    report("E2E-06", detection_ms=delay, boundary="real 100s watchdog and durable outage")
    gap = int(lab.query("SELECT gap_count FROM reachability")[0][0])
    restore_dir = lab.db.parent / "restore"
    restore_dir.mkdir(mode=0o700)
    restored = Lab(restore_dir)
    refusal = subprocess.run(
        [sys.executable, "-m", "signum", "backup-db", str(lab.db), str(restored.db)],
        env=lab.env,
        cwd=ROOT,
        capture_output=True,
        timeout=30,
    )
    assert refusal.returncode == 1 and not restored.db.exists()
    assert lab.request("/health/ready")[0] == 200
    lab.kill()
    wal = Path(str(lab.db) + "-wal")
    assert wal.is_file() and wal.stat().st_size > 32
    assert lab.cli("backup-db", str(lab.db), str(restored.db)) == "BACKUP_VERIFIED"
    assert restored.query("PRAGMA integrity_check") == [("ok",)]
    assert restored.query("PRAGMA foreign_key_check") == []
    assert restored.query("SELECT outage_id FROM reachability") == [(outage,)]
    assert restored.query("SELECT * FROM notification_outbox") == lab.query(
        "SELECT * FROM notification_outbox"
    )
    report("BACKUP-E2E-01", boundary="real owner refusal and offline copy of crash-surviving WAL")
    old_sid = sid
    lab.launch()
    assert lab.query("SELECT outage_id FROM reachability") == [(outage,)]
    assert lab.query("SELECT gap_count FROM reachability") == [(gap + 1,)]
    assert lab.post(
        "challenge",
        {"schema_version": 1, "gateway_id": GATEWAY, "session_id": sid, "sequence": 7},
        status=409,
    )["code"] in ("SESSION_FENCED", "SESSION_EXPIRED")
    sid = lab.session()
    lab.beat(sid, 1, None)
    assert lab.query("SELECT state FROM reachability") == [("RECOVERING",)]
    time.sleep(1.2)
    lab.beat(sid, 2, None)
    assert lab.query("SELECT state FROM reachability") == [("ONLINE",)]
    assert not lab.active()
    assert lab.query("SELECT DISTINCT status FROM component_evidence") == [("UNKNOWN",)]
    assert lab.query("SELECT count(*) FROM reachability_events") == [(2,)]
    assert lab.query("PRAGMA integrity_check") == [("ok",)]
    assert lab.query("PRAGMA foreign_key_check") == []
    report("E2E-07", boundary="actual process kill/restart, epoch fence, same outage recovery")

    lab.kill()
    restored.token = lab.token
    restored.start_time = lab.start_time
    restored.cli("init-db", str(restored.db))
    try:
        restored.launch()
        assert restored.active() == {"REACHABILITY_LOST"}
        assert restored.query("SELECT outage_id FROM reachability") == [(outage,)]
        assert restored.post(
            "challenge",
            {"schema_version": 1, "gateway_id": GATEWAY, "session_id": old_sid, "sequence": 7},
            status=409,
        )["code"] in ("SESSION_FENCED", "SESSION_EXPIRED")
        new_sid = restored.session()
        restored.beat(new_sid, 1, None)
        assert restored.query("SELECT state FROM reachability") == [("RECOVERING",)]
        time.sleep(1.2)
        restored.beat(new_sid, 2, None)
        assert restored.query("SELECT state FROM reachability") == [("ONLINE",)]
        assert not restored.active()
        assert restored.query("PRAGMA integrity_check") == [("ok",)]
        assert restored.query("PRAGMA foreign_key_check") == []
        assert lab.query("SELECT state FROM reachability") == [("ONLINE",)]
        report("BACKUP-E2E-02", boundary="restored copy boots, fences old session, preserves episode")
    finally:
        restored.kill()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-e2e-") as directory:
        lab = Lab(Path(directory))
        try:
            run(lab)
        finally:
            lab.kill()
    print("SYSTEM_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
