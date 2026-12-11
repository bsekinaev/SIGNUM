"""Telegram Bot API adapter; no redirects, URL logging or ambient proxies."""

import http.client
import json
import re
import ssl
from dataclasses import dataclass, field
from typing import cast

from signum.providers.messages import render
from signum.storage.delivery import MAX_RETRY_AFTER_MS, Lease, Result

HOST = "api.telegram.org"
TIMEOUT_SECONDS = 5
MAX_RESPONSE = 16_384


@dataclass(frozen=True)
class TelegramConfig:
    token: str = field(repr=False)
    chat_id: str = field(repr=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{20,100}", self.token):
            raise ValueError("invalid Telegram credential")
        if not re.fullmatch(r"-?[0-9]{1,20}", self.chat_id):
            raise ValueError("invalid Telegram destination")


def _retry_after(payload: dict[str, object]) -> Result:
    parameters = payload.get("parameters")
    if isinstance(parameters, dict):
        value = parameters.get("retry_after")
        if type(value) is int and value > 0:
            if value * 1000 > MAX_RETRY_AFTER_MS:
                # Beyond the bounded horizon, stop this channel rather than send early.
                return Result("RETRY", hold=True)
            return Result("RETRY", value * 1000)
    return Result("RETRY", 60_000)


def classify(status: int, raw: bytes) -> Result:
    if len(raw) > MAX_RESPONSE:
        return Result("UNKNOWN")
    try:
        value: object = json.loads(raw)
    except (ValueError, RecursionError):
        value = None
    payload = cast(dict[str, object], value) if isinstance(value, dict) else {}
    if status == 429:
        return _retry_after(payload)
    if status in (400, 401, 403, 404) or 300 <= status < 400:
        return Result("PERM_FAILED")
    if status == 200:
        if payload.get("ok") is True:
            result = payload.get("result")
            if isinstance(result, dict) and type(result.get("message_id")) is int:
                return Result("ACCEPTED")
        if payload.get("ok") is False:
            code = payload.get("error_code")
            if code == 429:
                return _retry_after(payload)
            if code in (400, 401, 403, 404):
                return Result("PERM_FAILED")
    # A 5xx, partial response or invalid ACK can follow provider acceptance.
    return Result("UNKNOWN")


class TelegramProvider:
    def __init__(self, config: TelegramConfig) -> None:
        self._config = config

    def _connection(self) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(
            HOST, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context()
        )

    def deliver(self, lease: Lease) -> Result:
        if lease.channel != "telegram":
            return Result("PERM_FAILED")
        message = render(lease)
        body = json.dumps(
            {"chat_id": self._config.chat_id, "text": message.body},
            ensure_ascii=False,
        ).encode("utf-8")
        conn = self._connection()
        try:
            try:
                conn.connect()
            except ssl.SSLCertVerificationError:
                return Result("PERM_FAILED")
            except (OSError, http.client.HTTPException):
                return Result("RETRY")
            conn.request(
                "POST",
                f"/bot{self._config.token}/sendMessage",
                body=body,
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            return classify(response.status, raw)
        except (OSError, http.client.HTTPException):
            return Result("UNKNOWN")
        finally:
            conn.close()
