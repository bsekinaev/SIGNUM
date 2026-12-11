import http.client
import json
import smtplib
from dataclasses import replace

import pytest

from signum.providers import smtp, telegram
from signum.providers.messages import render
from signum.storage.delivery import Lease

EPISODE = "a" * 32
LEASE = Lease(
    outbox_id=1,
    token="synthetic-lease",
    channel="telegram",
    gateway_id="gw_" + "b" * 32,
    category="REACHABILITY_LOST",
    episode_id=EPISODE,
    kind="OPEN",
    attempt_no=1,
)


@pytest.mark.parametrize(
    ("status", "payload", "outcome", "delay"),
    [
        (200, {"ok": True, "result": {"message_id": 42}}, "ACCEPTED", 0),
        (200, {"ok": True}, "UNKNOWN", 0),
        (200, {"ok": False, "error_code": 403}, "PERM_FAILED", 0),
        (429, {"parameters": {"retry_after": 90}}, "RETRY", 90_000),
        (429, {}, "RETRY", 60_000),
        (429, {"parameters": {"retry_after": 86401}}, "RETRY", 86_401_000),
        (429, {"parameters": {"retry_after": 2592000}}, "RETRY", 2_592_000_000),
        (401, {}, "PERM_FAILED", 0),
        (403, {}, "PERM_FAILED", 0),
        (302, {}, "PERM_FAILED", 0),
        (503, {}, "UNKNOWN", 0),
    ],
)
def test_telegram_result(status: int, payload: object, outcome: str, delay: int) -> None:
    result = telegram.classify(status, json.dumps(payload).encode())
    assert (result.outcome, result.retry_after_ms) == (outcome, delay)


def test_telegram_overlong_retry_holds_channel() -> None:
    for status, payload in (
        (429, {"parameters": {"retry_after": 2592001}}),
        (200, {"ok": False, "error_code": 429, "parameters": {"retry_after": 10**100}}),
    ):
        result = telegram.classify(status, json.dumps(payload).encode())
        assert result.outcome == "RETRY" and result.hold and result.retry_after_ms == 0


def test_telegram_invalid_ack() -> None:
    assert telegram.classify(200, b"{").outcome == "UNKNOWN"
    assert telegram.classify(200, b"x" * 16385).outcome == "UNKNOWN"
    body = b'{"ok":true,"result":{"message_id":true}}'
    assert telegram.classify(200, body).outcome == "UNKNOWN"


def test_telegram_https_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, object] = {}

    class Response:
        status = 200

        def read(self, limit: int) -> bytes:
            assert limit == telegram.MAX_RESPONSE + 1
            return b'{"ok":true,"result":{"message_id":42}}'

    class Connection:
        def __init__(self, host: str, **kwargs: object) -> None:
            calls.update(host=host, **kwargs)

        def connect(self) -> None:
            pass

        def request(self, method: str, path: str, **kwargs: object) -> None:
            calls.update(method=method, path=path, **kwargs)

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            calls["closed"] = True

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    config = telegram.TelegramConfig("123:" + "a" * 32, "-123")
    provider = telegram.TelegramProvider(config)
    assert provider.deliver(LEASE).outcome == "ACCEPTED"
    assert calls["host"] == "api.telegram.org"
    assert calls["method"] == "POST"
    assert calls["path"] == "/bot" + config.token + "/sendMessage"
    assert calls["closed"] is True
    assert config.token not in repr(config)


@pytest.mark.parametrize(
    ("code", "expected"),
    [(421, "RETRY"), (450, "RETRY"), (535, "PERM_FAILED"), (550, "PERM_FAILED")],
)
def test_smtp_status(code: int, expected: str) -> None:
    assert smtp.classify(code).outcome == expected


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("accepted", "ACCEPTED"),
        ("connect", "RETRY"),
        ("data", "UNKNOWN"),
        ("rcpt", "PERM_FAILED"),
    ],
)
def test_smtp_tls_send(monkeypatch: pytest.MonkeyPatch, stage: str, expected: str) -> None:
    calls: dict[str, object] = {}

    class Client:
        def __init__(self, host: str, port: int, **kwargs: object) -> None:
            calls.update(host=host, port=port, **kwargs)
            if stage == "connect":
                raise TimeoutError

        def ehlo(self) -> tuple[int, bytes]:
            return 250, b"synthetic"

        def login(self, username: str, password: str) -> tuple[int, bytes]:
            return 235, b"synthetic"

        def mail(self, sender: str) -> tuple[int, bytes]:
            return 250, b"synthetic"

        def rcpt(self, recipient: str) -> tuple[int, bytes]:
            return (550 if stage == "rcpt" else 250), b"synthetic"

        def data(self, body: bytes) -> tuple[int, bytes]:
            calls["body"] = body
            if stage == "data":
                raise TimeoutError
            return 250, b"synthetic"

        def close(self) -> None:
            calls["closed"] = True

    monkeypatch.setattr(smtplib, "SMTP_SSL", Client)
    config = smtp.EmailConfig(
        "smtp.example.invalid",
        465,
        "synthetic-user",
        "synthetic-password",
        "sender@example.invalid",
        "receiver@example.invalid",
    )
    assert smtp.EmailProvider(config).deliver(replace(LEASE, channel="email")).outcome == expected
    assert calls["host"] == config.host
    assert calls["port"] == 465
    assert calls.get("closed", False) is (stage != "connect")
    assert config.password not in repr(config)


def test_notification_privacy_and_recovery() -> None:
    message = render(replace(LEASE, kind="RECOVERED"))
    assert EPISODE in message.body
    assert "Первоначальное уведомление могло не быть доставлено." in message.body
    assert LEASE.token not in message.body
    with pytest.raises(ValueError):
        render(replace(LEASE, category="untrusted\nheader"))
    with pytest.raises(ValueError):
        smtp.EmailConfig("smtp.example.invalid", 465, "u", "p", "x\ny@a.invalid", "b@a.invalid")
