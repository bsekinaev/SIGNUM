"""Mixed-channel network E2E; real HTTPS and SMTP/TLS, no external traffic."""

import http.client
import json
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
from smtp_delivery import Sink, wait_sql
from system import Lab, report

from signum.api import create_app
from signum.providers.smtp import EmailConfig, EmailProvider
from signum.providers.telegram import TelegramConfig, TelegramProvider
from signum.settings import Settings

TOKEN = "123:" + "a" * 32


class LoopbackTelegram(TelegramProvider):
    """Test-only subclass; the installed adapter has no endpoint override setting."""

    def __init__(self, port: int, cert: Path, mismatch: bool) -> None:
        super().__init__(TelegramConfig(TOKEN, "-123"))
        self.port = port
        self.cert = cert
        self.mismatch = mismatch

    def _connection(self) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(
            "localhost" if self.mismatch else "127.0.0.1",
            port=self.port,
            timeout=5,
            context=ssl.create_default_context(cafile=str(self.cert)),
        )


class TelegramSink(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, context: ssl.SSLContext) -> None:
        self.received: Queue[tuple[float, str]] = Queue()
        self.requests: Queue[tuple[float, str]] = Queue()
        self.count = 0
        self.long_delay: int | None = None
        super().__init__(("127.0.0.1", 0), Handler)
        self.socket = context.wrap_socket(self.socket, server_side=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        # Never log the Bot API path.
        pass

    def do_POST(self) -> None:
        if self.path != f"/bot{TOKEN}/sendMessage":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 8192:
            self.send_error(400)
            return
        payload = json.loads(self.rfile.read(length))
        assert payload["chat_id"] == "-123"
        message = payload["text"]
        now = time.monotonic()
        server = self.server
        server.count += 1
        server.requests.put((now, message))
        if server.long_delay is not None:
            status = 429
            response = {"ok": False, "parameters": {"retry_after": server.long_delay}}
        elif server.count == 1:
            status = 429
            response = {"ok": False, "parameters": {"retry_after": 18}}
        else:
            server.received.put((now, message))
            if server.count == 2:
                # The receiver has accepted the message but drops the response.
                self.close_connection = True
                return
            status = 200
            response = {"ok": True, "result": {"message_id": server.count}}
        raw = json.dumps(response).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def launch_server() -> None:
    telegram_port, smtp_port, cert, mismatch = sys.argv[2:]
    assert len(sys.argv) == 6
    settings = Settings()
    assert settings.environment == "test"
    providers = {
        "telegram": LoopbackTelegram(int(telegram_port), Path(cert), mismatch == "yes"),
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


def start_lab(path: Path, telegram: TelegramSink, smtp: Sink, cert: Path, mismatch: bool) -> Lab:
    path.mkdir()
    lab = Lab(path)
    lab.setup()
    lab.env["SSL_CERT_FILE"] = str(cert)
    lab.ready_reason = "local_delivery_enabled"
    lab.server_args = [
        str(Path(__file__).resolve()),
        "--server",
        str(telegram.server_address[1]),
        str(smtp.server_address[1]),
        str(cert),
        "yes" if mismatch else "no",
    ]
    try:
        lab.launch()
    except BaseException:
        lab.kill()
        raise
    return lab


def incident(lab: Lab) -> str:
    # Preserve the multi-job rate-limit/fault coverage with independent incidents,
    # rather than relying on duplicate notifications from the two VPNs.
    lab.extra_failures = True
    sid = lab.session()
    for seq in (1, 2, 3):
        lab.beat(sid, seq, seq)
        time.sleep(1.2)
    assert lab.active() == {
        "MAIN_VPN_DOWN",
        "TORRENT_VPN_DOWN",
        "BOTH_VPN_DOWN",
        "DNS_DOWN",
        "HEALTH_CORE_DOWN",
    }
    return sid


def graceful(lab: Lab) -> None:
    assert lab.proc is not None
    lab.proc.terminate()
    lab.proc.wait(timeout=45)
    assert lab.proc.returncode in (0, -15)
    lab.proc = None
    lab.cli("init-db", str(lab.db))


def mixed(path: Path, telegram: TelegramSink, smtp: Sink, cert: Path) -> None:
    lab = start_lab(path, telegram, smtp, cert, False)
    try:
        sid = incident(lab)
        first_time, first_message = telegram.requests.get(timeout=15)
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab,
            "SELECT state FROM notification_outbox WHERE channel='email'",
            [("ACCEPTED",)],
            timeout=10,
        )
        assert telegram.received.empty()
        report("NET-E2E-01", boundary="real SMTP receipt while HTTPS channel rate limited")
        second_time, second_message = telegram.requests.get(timeout=30)
        assert second_time - first_time >= 17.9
        assert first_message == second_message
        report("NET-E2E-02", delay_ms=round((second_time - first_time) * 1000))
        accepted_time, accepted_message = telegram.received.get(timeout=5)
        assert accepted_time == second_time and accepted_message == second_message
        # The other queued Telegram messages may proceed; the lost ACK is retried.
        messages = [accepted_message]
        for _ in range(3):
            _, message = telegram.received.get(timeout=45)
            messages.append(message)
        assert messages.count(first_message) == 2
        wait_sql(
            lab,
            """
            SELECT a.outcome FROM delivery_attempts a JOIN notification_outbox o USING(outbox_id)
            WHERE o.channel='telegram' AND o.outbox_id=(
                SELECT min(outbox_id) FROM notification_outbox
                WHERE channel='telegram' AND attempt_count>0
            ) ORDER BY a.attempt_no
            """,
            [("RETRY",), ("UNKNOWN",), ("ACCEPTED",)],
        )
        wait_sql(
            lab,
            "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'",
            [(4,)],
        )
        report("NET-E2E-03", boundary="lost HTTP ACK, UNKNOWN, actual duplicate and durable retry")
        for seq in (4, 5):
            lab.beat(sid, seq, seq, "OK")
            time.sleep(1.2)
        assert smtp.received.get(timeout=15)
        for _ in range(3):
            _, message = telegram.received.get(timeout=15)
            assert "Эпизод завершён" in message
        wait_sql(
            lab,
            "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'",
            [(8,)],
        )
        assert not lab.active()
        graceful(lab)
        report("NET-E2E-04", boundary="both network channels receive recovery and stop cleanly")
    finally:
        lab.kill()


def reject_tls(path: Path, telegram: TelegramSink, smtp: Sink, cert: Path) -> None:
    # Drain request records from the previous case, not the actual receipt queue.
    count = telegram.count
    lab = start_lab(path, telegram, smtp, cert, True)
    try:
        incident(lab)
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab,
            """
            SELECT state,count(*) FROM notification_outbox WHERE channel='telegram'
            GROUP BY state ORDER BY state
            """,
            [("COALESCED", 2), ("PERM_FAILED", 3)],
        )
        assert telegram.count == count
        assert telegram.received.empty()
        wait_sql(
            lab,
            "SELECT state FROM notification_outbox WHERE channel='email'",
            [("ACCEPTED",)],
        )
        epoch = lab.query("SELECT epoch FROM admission_epoch")
        outbox = lab.query("SELECT outbox_id,state,attempt_count FROM notification_outbox")
        diagnostic = json.loads(lab.cli("delivery-status", str(lab.db)))
        assert diagnostic["scope"] == "persisted_outbox"
        assert diagnostic["schema_version"] == 1
        assert diagnostic["channels"]["telegram"]["permanent_failures"] == 3
        assert diagnostic["channels"]["telegram"]["open_incident_terminal_failures"] == 3
        assert diagnostic["channels"]["telegram"]["pending"] == 0
        assert diagnostic["channels"]["email"]["accepted"] == 1
        assert lab.query("SELECT epoch FROM admission_epoch") == epoch
        assert lab.query("SELECT outbox_id,state,attempt_count FROM notification_outbox") == outbox
        assert lab.request("/health/ready")[0] == 200
        report("NET-E2E-06", boundary="actual CLI reads terminal delivery failures during runtime")
        graceful(lab)
        report("NET-E2E-05", boundary="real TLS hostname rejection, no HTTP send, email unaffected")
    finally:
        lab.kill()


def long_pause(path: Path, telegram: TelegramSink, smtp: Sink, cert: Path, delay: int) -> None:
    telegram.long_delay = delay
    count = telegram.count
    hold = delay > 2_592_000
    recorded = None if hold else delay * 1000
    lab = start_lab(path, telegram, smtp, cert, False)
    try:
        incident(lab)
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab,
            "SELECT delay_ms FROM delivery_channel_pause WHERE channel='telegram'",
            [(recorded,)],
        )
        wait_sql(
            lab,
            "SELECT state FROM notification_outbox WHERE channel='email'",
            [("ACCEPTED",)],
        )
        assert telegram.count == count + 1
        assert lab.query(
            "SELECT count(*) FROM delivery_attempts a JOIN notification_outbox o USING(outbox_id) "
            "WHERE o.channel='telegram' AND a.outcome='RETRY'"
        ) == [(1,)]
        old_epoch = lab.query("SELECT epoch FROM delivery_channel_pause")
        graceful(lab)
        lab.launch()
        deadline = time.monotonic() + 10
        while lab.query("SELECT epoch FROM delivery_channel_pause") == old_epoch:
            assert time.monotonic() < deadline
            time.sleep(0.25)
        sid = lab.session()
        lab.beat(sid, 1, None)
        time.sleep(3)
        assert telegram.count == count + 1 and telegram.received.empty()
        assert lab.query("SELECT delay_ms FROM delivery_channel_pause") == [(recorded,)]
        diagnostic = json.loads(lab.cli("delivery-status", str(lab.db)))
        channel = diagnostic["channels"]["telegram"]
        assert channel["manual_hold"] == int(hold)
        assert channel["recorded_pause_delay_ms"] == (recorded or 0)
        assert channel["permanent_failures"] == 0 and channel["pending"] == 3
        assert diagnostic["channels"]["email"]["accepted"] == 1
        assert lab.request("/health/ready")[0] == 200
        if hold:
            refusal = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "signum",
                    "release-channel-hold",
                    str(lab.db),
                    "telegram",
                    "--confirm-provider-cleared",
                ],
                env=lab.env,
                capture_output=True,
                timeout=15,
            )
            assert refusal.returncode == 1
            assert lab.query("SELECT delay_ms FROM delivery_channel_pause") == [(None,)]
        graceful(lab)
        report(
            "NET-E2E-08" if hold else "NET-E2E-07",
            boundary="real HTTPS 429, durable channel pause, restart and independent SMTP",
            retry_after_seconds=delay,
        )
        if hold:
            args = ["release-channel-hold", str(lab.db), "telegram"]
            before = lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id")
            attempts = lab.query("SELECT * FROM delivery_attempts ORDER BY attempt_id")
            epoch = lab.query("SELECT * FROM admission_epoch")
            refusal = subprocess.run(
                [sys.executable, "-m", "signum", *args],
                env=lab.env,
                capture_output=True,
                timeout=15,
            )
            assert refusal.returncode != 0
            assert lab.query("SELECT delay_ms FROM delivery_channel_pause") == [(None,)]
            assert lab.cli(*args, "--confirm-provider-cleared") == "CHANNEL_HOLD_RELEASED"
            assert lab.query("SELECT * FROM notification_outbox ORDER BY outbox_id") == before
            assert lab.query("SELECT * FROM delivery_attempts ORDER BY attempt_id") == attempts
            assert lab.query("SELECT * FROM admission_epoch") == epoch
            assert lab.query("SELECT channel,release_count FROM delivery_hold_release") == [
                ("telegram", 1)
            ]
            telegram.long_delay = None
            lab.launch()
            wait_sql(
                lab,
                "SELECT count(*) FROM notification_outbox "
                "WHERE channel='telegram' AND state='ACCEPTED'",
                [(3,)],
                timeout=40,
            )
            assert telegram.count == count + 4
            assert lab.query("SELECT count(*) FROM delivery_channel_pause") == [(0,)]
            graceful(lab)
            report("NET-E2E-09", boundary="offline confirmed hold release and real HTTPS recovery")
    finally:
        lab.kill()
        telegram.long_delay = None


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-network-e2e-") as directory:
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
        with TelegramSink(context) as telegram, Sink(context) as smtp:
            smtp.first = False
            threads = [Thread(target=s.serve_forever, daemon=True) for s in (telegram, smtp)]
            for thread in threads:
                thread.start()
            try:
                mixed(path / "mixed", telegram, smtp, cert)
                reject_tls(path / "reject", telegram, smtp, cert)
                long_pause(path / "long", telegram, smtp, cert, 86_401)
                long_pause(path / "hold", telegram, smtp, cert, 2_592_001)
            finally:
                telegram.shutdown()
                smtp.shutdown()
                for thread in threads:
                    thread.join(timeout=5)
    print("MIXED_NETWORK_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--server":
        launch_server()
    else:
        main()
