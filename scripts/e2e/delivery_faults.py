"""Linux process fault E2E against actual local TLS receivers."""

import http.client
import json
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from threading import Thread

import uvicorn
from network_delivery import TOKEN, LoopbackTelegram, graceful, incident
from smtp_delivery import Sink, wait_sql
from system import Lab, report

from signum.api import create_app
from signum.providers.smtp import EmailConfig, EmailProvider
from signum.settings import Settings


class MarkedTelegram(LoopbackTelegram):
    """Test-only PID evidence, not a production diagnostic or transport override."""

    def __init__(self, port: int, cert: Path, marker: Path) -> None:
        super().__init__(port, cert, False)
        self.marker = marker

    def _connection(self) -> http.client.HTTPSConnection:
        self.marker.write_text(f"{os.getpid()} {os.getppid()}", encoding="ascii")
        return super()._connection()


class SlowSink(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, context: ssl.SSLContext) -> None:
        self.requests: Queue[tuple[float, str]] = Queue()
        self.received: Queue[str] = Queue()
        self.count = 0
        super().__init__(("127.0.0.1", 0), Handler)
        self.socket = context.wrap_socket(self.socket, server_side=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        if self.path != f"/bot{TOKEN}/sendMessage":
            self.send_error(404)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 8192:
            self.send_error(400)
            return
        payload = json.loads(self.rfile.read(size))
        assert payload["chat_id"] == "-123"
        message = payload["text"]
        self.server.count += 1
        self.server.requests.put((time.monotonic(), message))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if self.server.count == 1:
            # Progress every second prevents a 5-second socket inactivity timeout.
            # No complete ACK is ever sent for the first attempt.
            self.send_header("Content-Length", "1024")
            self.end_headers()
            try:
                for _ in range(45):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(1)
            except OSError:
                pass
            return
        self.server.received.put(message)
        raw = json.dumps({"ok": True, "result": {"message_id": self.server.count}}).encode()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def launch_server() -> None:
    telegram_port, smtp_port, cert, marker = sys.argv[2:]
    settings = Settings()
    assert settings.environment == "test"
    providers = {
        "telegram": MarkedTelegram(int(telegram_port), Path(cert), Path(marker)),
        "email": EmailProvider(
            EmailConfig(
                "127.0.0.1",
                int(smtp_port),
                "synthetic",
                "synthetic",
                "sender@example.invalid",
                "receiver@example.invalid",
            )
        ),
    }
    app = create_app(settings, test_providers=providers)
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False, workers=1, proxy_headers=False)


def first_attempt(lab: Lab, outcome: str, timeout: float) -> None:
    wait_sql(
        lab,
        """
        SELECT a.outcome FROM delivery_attempts a JOIN notification_outbox o USING(outbox_id)
        WHERE o.channel='telegram' AND o.outbox_id=(
            SELECT min(outbox_id) FROM notification_outbox
                    WHERE channel='telegram' AND attempt_count>0
        ) AND a.attempt_no=1
        """,
        [(outcome,)],
        timeout=timeout,
    )


def child_pid(lab: Lab, marker: Path) -> int:
    assert lab.proc is not None
    pid, parent = map(int, marker.read_text(encoding="ascii").split())
    assert parent == lab.proc.pid and pid != parent and pid > 1
    # Independently confirm Linux parent identity before any signal.
    status = Path(f"/proc/{pid}/status").read_text()
    actual = next(line for line in status.splitlines() if line.startswith("PPid:"))
    assert int(actual.split()[1]) == parent
    return pid


def fault(path: Path, cert: Path, context: ssl.SSLContext, *, mode: str) -> None:
    path.mkdir()
    marker = path / "worker.pid"
    with SlowSink(context) as telegram, Sink(context) as smtp:
        smtp.first = False
        threads = [Thread(target=s.serve_forever, daemon=True) for s in (telegram, smtp)]
        for thread in threads:
            thread.start()
        lab = Lab(path)
        lab.isolate_process_group = True
        try:
            lab.setup()
            lab.env["SSL_CERT_FILE"] = str(cert)
            lab.ready_reason = "local_delivery_enabled"
            lab.server_args = [
                str(Path(__file__).resolve()),
                "--server",
                str(telegram.server_address[1]),
                str(smtp.server_address[1]),
                str(cert),
                str(marker),
            ]
            lab.launch()
            sid = incident(lab)
            started, message = telegram.requests.get(timeout=15)
            pid = child_pid(lab, marker)
            if mode == "kill":
                os.kill(pid, signal.SIGKILL)
            assert smtp.received.get(timeout=15)
            wait_sql(
                lab,
                "SELECT state FROM notification_outbox WHERE channel='email'",
                [("ACCEPTED",)],
            )
            # Actual ingest remains available while the provider is stuck or dies.
            if mode != "kill":
                first_attempt(lab, "INFLIGHT", 2)
            lab.beat(sid, 4, 4)
            assert lab.request("/health/live")[0] == 200
            if mode == "crash":
                first_attempt(lab, "INFLIGHT", 2)
                assert lab.proc is not None
                assert os.getpgid(pid) == lab.proc.pid
                # Kill only the new, isolated test service process group.
                lab.kill()
                status = Path(f"/proc/{pid}/status")
                deadline = time.monotonic() + 5
                while status.exists() and time.monotonic() < deadline:
                    try:
                        if "\nState:\tZ" in status.read_text():
                            break
                    except (FileNotFoundError, ProcessLookupError):
                        break
                    time.sleep(0.1)
                try:
                    assert "\nState:\tZ" in status.read_text(), "old provider still running"
                except (FileNotFoundError, ProcessLookupError):
                    pass
                lab.launch()
                first_attempt(lab, "UNKNOWN", 10)
                assert lab.active() == {
                    "MAIN_VPN_DOWN",
                    "TORRENT_VPN_DOWN",
                    "BOTH_VPN_DOWN",
                    "DNS_DOWN",
                    "HEALTH_CORE_DOWN",
                }
                assert lab.post(
                    "challenge",
                    {
                        "schema_version": 1,
                        "gateway_id": "gw_" + "a" * 32,
                        "session_id": sid,
                        "sequence": 5,
                    },
                    status=409,
                )["code"] in ("SESSION_FENCED", "SESSION_EXPIRED")
                sid = lab.session()
                lab.beat(sid, 1, None)
                report("FAULT-E2E-05", boundary="real process group kill and epoch-fenced restart")
            else:
                first_attempt(lab, "UNKNOWN", 26)
                elapsed = time.monotonic() - started
                assert not Path(f"/proc/{pid}").exists(), "old child was not reaped"
                if mode == "kill":
                    assert elapsed < 15, elapsed
                    case = "FAULT-E2E-02"
                else:
                    assert 15 <= elapsed <= 27, elapsed
                    case = "FAULT-E2E-01"
                report(case, unknown_ms=round(elapsed * 1000), child_reaped=True)

            # The original incomplete attempt must be retried, not marked ACCEPTED.
            messages = [telegram.received.get(timeout=35) for _ in range(3)]
            assert messages.count(message) == 1
            wait_sql(
                lab,
                "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'",
                [(4,)],
            )
            wait_sql(
                lab,
                """
                SELECT a.outcome FROM delivery_attempts a
                JOIN notification_outbox o USING(outbox_id)
                WHERE o.channel='telegram' AND o.outbox_id=(
                    SELECT min(outbox_id) FROM notification_outbox
                    WHERE channel='telegram' AND attempt_count>0
                ) ORDER BY a.attempt_no
                """,
                [("UNKNOWN",), ("ACCEPTED",)],
            )
            assert lab.query("PRAGMA integrity_check") == [("ok",)]
            graceful(lab)
            report(
                {"kill": "FAULT-E2E-04", "deadline": "FAULT-E2E-03", "crash": "FAULT-E2E-06"}[mode],
                boundary="durable retry, independent receiver, clean shutdown",
            )
        finally:
            lab.kill()
            telegram.shutdown()
            smtp.shutdown()
            for thread in threads:
                thread.join(timeout=5)


def main() -> None:
    assert sys.platform == "linux"
    with tempfile.TemporaryDirectory(prefix="signum-fault-e2e-") as directory:
        path = Path(directory)
        cert = path / "cert.pem"
        key = path / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        fault(path / "deadline", cert, context, mode="deadline")
        fault(path / "kill", cert, context, mode="kill")
        fault(path / "crash", cert, context, mode="crash")
    print("DELIVERY_FAULT_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--server":
        launch_server()
    else:
        main()
