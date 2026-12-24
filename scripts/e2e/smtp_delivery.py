"""Actual local SMTP/TLS E2E through the installed SIGNUM CLI, no provider mocks."""

import json
import socketserver
import ssl
import subprocess
import tempfile
import time
from email import policy
from email.parser import BytesParser
from pathlib import Path
from queue import Queue
from threading import Thread

from system import Lab, report


class Sink(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, context: ssl.SSLContext) -> None:
        self.context = context
        self.received: Queue[bytes] = Queue()
        self.rejected: Queue[bool] = Queue()
        self.first = True
        super().__init__(("127.0.0.1", 0), Handler)

    def get_request(self):
        sock, address = super().get_request()
        try:
            sock.settimeout(5)
            return self.context.wrap_socket(sock, server_side=True), address
        except OSError:
            sock.close()
            raise


class Handler(socketserver.StreamRequestHandler):
    def reply(self, text: bytes) -> None:
        self.wfile.write(text + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        authenticated = False
        sender = False
        recipient = False
        self.reply(b"220 loopback SMTP test sink")
        while True:
            raw = self.rfile.readline(8193)
            if not raw or len(raw) > 8192:
                return
            verb, _, args = raw.strip().partition(b" ")
            verb = verb.upper()
            if verb == b"EHLO":
                self.wfile.write(b"250-loopback\r\n250 AUTH PLAIN\r\n")
                self.wfile.flush()
            elif verb == b"AUTH" and args.startswith(b"PLAIN "):
                authenticated = True
                self.reply(b"235 authenticated")
            elif verb == b"MAIL" and authenticated:
                sender = True
                self.reply(b"250 sender accepted")
            elif verb == b"RCPT" and sender:
                recipient = True
                self.reply(b"250 recipient accepted")
            elif verb == b"DATA" and recipient:
                self.reply(b"354 end with dot")
                body = bytearray()
                while True:
                    line = self.rfile.readline(8193)
                    if not line or len(body) + len(line) > 16384:
                        return
                    if line == b".\r\n":
                        break
                    body.extend(line[1:] if line.startswith(b"..") else line)
                if self.server.first:
                    self.server.first = False
                    self.server.rejected.put(True)
                    self.reply(b"451 synthetic temporary rejection")
                else:
                    self.server.received.put(bytes(body))
                    self.reply(b"250 message accepted")
                return
            else:
                self.reply(b"503 invalid command")


def wait_sql(lab: Lab, statement: str, expected: object, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        assert lab.proc is not None and lab.proc.poll() is None
        if lab.query(statement) == expected:
            return
        time.sleep(0.25)
    raise AssertionError("durable delivery state did not match")


def main(fixture_tls: Path | None = None) -> None:
    with tempfile.TemporaryDirectory(prefix="signum-smtp-e2e-") as directory:
        path = Path(directory)
        # Hosted Docker test supplies ephemeral, synthetic TLS files generated
        # on the runner; the production image need not contain the openssl CLI.
        cert = (fixture_tls or path) / "cert.pem"
        key = (fixture_tls or path) / "key.pem"
        if fixture_tls is None:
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
        with Sink(context) as sink:
            thread = Thread(target=sink.serve_forever, daemon=True)
            thread.start()
            lab = Lab(path)
            try:
                lab.setup()
                secret = path / "email.json"
                secret.write_text(
                    json.dumps(
                        {
                            "host": "127.0.0.1",
                            "port": sink.server_address[1],
                            "username": "synthetic",
                            "password": "synthetic",
                            "sender": "sender@example.invalid",
                            "recipient": "receiver@example.invalid",
                        }
                    ),
                    encoding="utf-8",
                )
                secret.chmod(0o600)
                lab.env.update(
                    SIGNUM_ENABLE_LOCAL_INGEST="true",
                    SIGNUM_EMAIL_SECRET_FILE=str(secret),
                    SSL_CERT_FILE=str(cert),
                )
                lab.ready_reason = "local_delivery_enabled"
                lab.launch()
                report("DEL-E2E-01", boundary="real CLI with SMTP secret and delivery lifecycle")
                # Supported offline administration cannot fence an active runtime.
                try:
                    lab.cli("init-db", str(lab.db))
                except subprocess.CalledProcessError as exc:
                    assert b"database owner unavailable" in exc.stderr
                else:
                    raise AssertionError("concurrent offline CLI acquired active database")
                report("DEL-E2E-02", boundary="cross-process database ownership")
                sid = lab.session()
                for seq in (1, 2, 3):
                    lab.beat(sid, seq, seq)
                    time.sleep(1.2)
                assert sink.rejected.get(timeout=15)
                wait_sql(
                    lab,
                    "SELECT outcome FROM delivery_attempts ORDER BY attempt_id",
                    [("RETRY",)],
                    timeout=10,
                )
                report("DEL-E2E-03", boundary="real SMTP 451 and durable retry")
                raw = sink.received.get(timeout=25)
                parsed = BytesParser(policy=policy.default).parsebytes(raw)
                assert "SIGNUM" in str(parsed["Subject"])
                assert "receiver@example.invalid" in str(parsed["To"])
                content = parsed.get_body()
                assert content is not None and "Оба VPN" in str(content.get_content())
                wait_sql(
                    lab,
                    "SELECT outcome FROM delivery_attempts ORDER BY attempt_id",
                    [("RETRY",), ("ACCEPTED",)],
                )
                states = lab.query("SELECT state FROM notification_outbox WHERE channel='email'")
                assert states == [("ACCEPTED",)]
                report("DEL-E2E-04", boundary="actual TLS SMTP receipt after backoff")
                for seq in (4, 5):
                    lab.beat(sid, seq, seq, "OK")
                    time.sleep(1.2)
                raw = sink.received.get(timeout=15)
                recovered = BytesParser(policy=policy.default).parsebytes(raw)
                assert "Эпизод завершён" in str(recovered["Subject"])
                wait_sql(
                    lab,
                    "SELECT outcome FROM delivery_attempts ORDER BY attempt_id",
                    [("RETRY",), ("ACCEPTED",), ("ACCEPTED",)],
                )
                assert not lab.active()
                assert lab.query("PRAGMA integrity_check") == [("ok",)]
                report("DEL-E2E-05", boundary="actual TLS recovery message")
                # Graceful SIGTERM on Linux, not a simulated lifespan.
                assert lab.proc is not None
                lab.proc.terminate()
                lab.proc.wait(timeout=45)
                assert lab.proc.returncode in (0, -15)
                lab.proc = None
                lab.cli("init-db", str(lab.db))
                report("DEL-E2E-06", boundary="graceful process stop and ownership release")
            finally:
                lab.kill()
                sink.shutdown()
                thread.join(timeout=5)
        print("SMTP_SYSTEM_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
