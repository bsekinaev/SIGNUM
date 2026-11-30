"""Bounded local HTTP adapter for protocol v1; no public deployment."""

import asyncio
import re
import time
from collections.abc import Callable
from typing import get_args

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from signum.protocol.models import (
    MAX_BODY_BYTES,
    ErrorCode,
    ErrorResponse,
    ProtocolError,
    WireModel,
)
from signum.runtime import LocalRuntime

MAX_ACTIVE = 4
RATE_PER_SECOND = 8.0
BURST = 16.0
BODY_TIMEOUT = 5.0
TOKEN = re.compile(r"(?i:bearer) ([A-Za-z0-9_-]{43})")
CONFLICTS = frozenset(
    {
        "SESSION_FENCED",
        "SESSION_EXPIRED",
        "SEQUENCE_INVALID",
        "SEQUENCE_CONFLICT",
        "CHALLENGE_INVALID",
        "CHALLENGE_EXPIRED",
        "UPTIME_REGRESSED",
    }
)
HEADERS = {"Cache-Control": "no-store"}


class AdmissionLimit:
    """One fixed-size global bucket; no attacker-controlled key allocation."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.tokens = BURST
        self.updated = self.clock()
        self.active = 0

    def enter(self) -> bool:
        now = self.clock()
        self.tokens = min(BURST, self.tokens + max(0, now - self.updated) * RATE_PER_SECOND)
        self.updated = now
        if self.active >= MAX_ACTIVE or self.tokens < 1:
            return False
        self.tokens -= 1
        self.active += 1
        return True

    def leave(self) -> None:
        self.active -= 1


def error_response(code: str) -> JSONResponse:
    if code not in get_args(ErrorCode):
        code = "UNAVAILABLE"
    error = ErrorResponse.model_validate({"schema_version": 1, "code": code})
    status = {
        "UNAUTHORIZED": 401,
        "BODY_SIZE": 413,
        "INVALID_BODY": 400,
        "RATE_LIMITED": 429,
    }.get(code, 409 if code in CONFLICTS else 503)
    headers = dict(HEADERS)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status == 429:
        headers["Retry-After"] = "1"
    return JSONResponse(error.model_dump(), status_code=status, headers=headers)


def extract_token(request: Request) -> str:
    values = request.headers.getlist("authorization")
    match = TOKEN.fullmatch(values[0]) if len(values) == 1 else None
    if match is None:
        raise ProtocolError("UNAUTHORIZED")
    return match.group(1)


async def read_body(request: Request) -> bytes:
    media = request.headers.getlist("content-type")
    encoding = request.headers.getlist("content-encoding")
    if (
        len(media) != 1
        or media[0].strip().lower() not in ("application/json", "application/json; charset=utf-8")
        or (encoding and encoding != ["identity"])
    ):
        raise ProtocolError("INVALID_BODY")
    lengths = request.headers.getlist("content-length")
    expected: int | None = None
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            raise ProtocolError("INVALID_BODY")
        expected = int(lengths[0])
        if expected > MAX_BODY_BYTES or expected == 0:
            raise ProtocolError("BODY_SIZE")
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    raise ProtocolError("BODY_SIZE")
                body.extend(chunk)
    except (TimeoutError, ClientDisconnect):
        raise ProtocolError("INVALID_BODY") from None
    if not body:
        raise ProtocolError("BODY_SIZE")
    if expected is not None and len(body) != expected:
        raise ProtocolError("INVALID_BODY")
    return bytes(body)


def install_ingestion(app: FastAPI, runtime_getter: Callable[[], LocalRuntime | None]) -> None:
    limit = AdmissionLimit()

    async def dispatch(request: Request, operation: str) -> JSONResponse:
        if not limit.enter():
            return error_response("RATE_LIMITED")
        try:
            token = extract_token(request)
            body = await read_body(request)
            runtime = runtime_getter()
            if runtime is None or not await runtime.ready():
                return error_response("UNAVAILABLE")
            handlers: dict[str, Callable[[str, bytes], WireModel]] = {
                "session": runtime.store.open,
                "challenge": runtime.store.challenge,
                "heartbeat": runtime.store.ingest,
            }
            # Retain the admission slot until the worker actually finishes,
            # including if the request task is cancelled during SQLite work.
            task = asyncio.create_task(asyncio.to_thread(handlers[operation], token, body))
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await task
                except Exception:
                    pass
                raise
            return JSONResponse(result.model_dump(), headers=HEADERS)
        except ProtocolError as exc:
            return error_response(str(exc))
        except Exception:
            return error_response("UNAVAILABLE")
        finally:
            limit.leave()

    @app.post("/api/v1/session")
    async def session(request: Request) -> JSONResponse:
        return await dispatch(request, "session")

    @app.post("/api/v1/challenge")
    async def challenge(request: Request) -> JSONResponse:
        return await dispatch(request, "challenge")

    @app.post("/api/v1/heartbeat")
    async def heartbeat(request: Request) -> JSONResponse:
        return await dispatch(request, "heartbeat")
