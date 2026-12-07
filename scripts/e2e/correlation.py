"""Actual network receipt for VPN correlation, independent failure and partial recovery."""

import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Thread

from network_delivery import TelegramSink, graceful, start_lab
from smtp_delivery import Sink, wait_sql
from system import report


def run(path: Path, telegram: TelegramSink, smtp: Sink, cert: Path) -> None:
    lab = start_lab(path, telegram, smtp, cert, False)
    try:
        sid = lab.session()
        for seq in (1, 2, 3):
            lab.beat(sid, seq, seq)
            time.sleep(1.2)
        assert lab.active() == {"MAIN_VPN_DOWN", "TORRENT_VPN_DOWN", "BOTH_VPN_DOWN"}
        _, message = telegram.received.get(timeout=15)
        assert "Оба VPN" in message
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab,
            "SELECT state,count(*) FROM notification_outbox GROUP BY state ORDER BY state",
            [("ACCEPTED", 2), ("COALESCED", 2)],
        )
        assert telegram.received.empty()
        assert lab.query(
            "SELECT count(*) FROM notification_outbox WHERE reason='CORRELATED_VPN'"
        ) == [(2,)]
        report("CORR-E2E-01", boundary="three technical incidents, one message per channel")

        for seq in (4, 5):
            lab.beat(sid, seq, seq, main="OK", torrent="DOWN")
            time.sleep(1.2)
        assert lab.active() == {"TORRENT_VPN_DOWN"}
        messages = [telegram.received.get(timeout=15)[1] for _ in range(2)]
        assert any("Авария" in m and "Отказ Torrent VPN" in m for m in messages)
        assert any("Эпизод завершён" in m and "Оба VPN" in m for m in messages)
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab,
            "SELECT state,count(*) FROM notification_outbox GROUP BY state ORDER BY state",
            [("ACCEPTED", 5), ("COALESCED", 2)],
        )
        report("CORR-E2E-02", boundary="partial recovery exposes remaining actual VPN failure")

        for seq in (6, 7):
            lab.beat(sid, seq, seq, "OK")
            time.sleep(1.2)
        _, message = telegram.received.get(timeout=15)
        assert "Эпизод завершён" in message and "Отказ Torrent VPN" in message
        wait_sql(
            lab,
            "SELECT state,count(*) FROM notification_outbox GROUP BY state ORDER BY state",
            [("ACCEPTED", 6), ("COALESCED", 2)],
        )
        assert not lab.active() and smtp.received.empty()
        report("CORR-E2E-03", boundary="remaining incident recovery, no phantom MAIN recovery")

        # A previously delivered individual incident is not rewritten when the other fails.
        for seq in (8, 9, 10):
            lab.beat(sid, seq, seq, main="DOWN", torrent="OK")
            time.sleep(1.2)
        _, message = telegram.received.get(timeout=15)
        assert "Авария" in message and "Отказ MAIN VPN" in message
        wait_sql(
            lab, "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'", [(7,)]
        )
        for seq in (11, 12, 13):
            lab.beat(sid, seq, seq)
            time.sleep(1.2)
        _, message = telegram.received.get(timeout=15)
        assert "Оба VPN" in message
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab, "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'", [(9,)]
        )
        assert lab.query(
            "SELECT count(*) FROM notification_outbox WHERE reason='CORRELATED_VPN'"
        ) == [(3,)]
        for seq in (14, 15):
            lab.beat(sid, seq, seq, "OK")
            time.sleep(1.2)
        messages = [telegram.received.get(timeout=15)[1] for _ in range(2)]
        assert any("Эпизод завершён" in m and "Отказ MAIN VPN" in m for m in messages)
        assert any("Эпизод завершён" in m and "Оба VPN" in m for m in messages)
        assert smtp.received.get(timeout=15)
        wait_sql(
            lab, "SELECT count(*) FROM notification_outbox WHERE state='ACCEPTED'", [(12,)]
        )
        assert not lab.active() and telegram.received.empty()
        assert lab.query("PRAGMA integrity_check") == [("ok",)]
        assert lab.query("PRAGMA foreign_key_check") == []
        graceful(lab)
        report("CORR-E2E-04", boundary="prior delivered individual OPEN retains its recovery")
    finally:
        lab.kill()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="signum-correlation-e2e-") as directory:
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
            telegram.count = 2  # Straight success path; retry behavior has its own E2E.
            smtp.first = False
            threads = [Thread(target=s.serve_forever, daemon=True) for s in (telegram, smtp)]
            for thread in threads:
                thread.start()
            try:
                run(path / "lab", telegram, smtp, cert)
            finally:
                telegram.shutdown()
                smtp.shutdown()
                for thread in threads:
                    thread.join(timeout=5)
    print("CORRELATION_SYSTEM_E2E_RESULT=PASS", flush=True)


if __name__ == "__main__":
    main()
