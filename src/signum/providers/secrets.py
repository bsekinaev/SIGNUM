"""Explicit POSIX-only loading of restricted provider configuration files."""

import json
import os
import stat
import sys
from pathlib import Path
from typing import cast

from signum.providers.smtp import EmailConfig
from signum.providers.telegram import TelegramConfig

MAX_SECRET_BYTES = 4096


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data: dict[str, object] = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("invalid secret configuration")
        data[key] = value
    return data


def _read(path: Path) -> dict[str, object]:
    # Parent directory must be trusted, owner-controlled and not writable by others.
    # The final component is opened without following symlinks; fstat checks the FD.
    if sys.platform == "win32":
        raise ValueError("provider secret files require POSIX permission checks")
    if os.name != "posix":
        raise ValueError("provider secret files require POSIX permission checks")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                or not 0 < info.st_size <= MAX_SECRET_BYTES
            ):
                raise ValueError("unsafe secret file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_SECRET_BYTES + 1)
            if not 0 < len(raw) <= MAX_SECRET_BYTES:
                raise ValueError("invalid secret size")
            value: object = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
            if not isinstance(value, dict):
                raise ValueError("invalid secret configuration")
            return cast(dict[str, object], value)
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError, AttributeError):
        raise ValueError("cannot load protected provider configuration") from None


def _string(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError("invalid provider configuration")
    return value


def load_telegram(path: Path) -> TelegramConfig:
    data = _read(path)
    if set(data) != {"token", "chat_id"}:
        raise ValueError("invalid Telegram configuration")
    return TelegramConfig(token=_string(data, "token"), chat_id=_string(data, "chat_id"))


def load_email(path: Path) -> EmailConfig:
    data = _read(path)
    if set(data) != {"host", "port", "username", "password", "sender", "recipient"}:
        raise ValueError("invalid SMTP configuration")
    port = data["port"]
    if type(port) is not int:
        raise ValueError("invalid SMTP configuration")
    return EmailConfig(
        host=_string(data, "host"),
        port=port,
        username=_string(data, "username"),
        password=_string(data, "password"),
        sender=_string(data, "sender"),
        recipient=_string(data, "recipient"),
    )
