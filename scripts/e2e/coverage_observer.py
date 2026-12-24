"""One-shot LAB-only observer; no database, credentials, restart or delivery access."""

import http.client
import json

# Match the isolated E2E server's loopback listener. No configurable remote target.
HOST = "127.0.0.1"
PORT = 8000


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous response")
        result[key] = value
    return result


def parse_health(status: int, raw: bytes) -> tuple[int, object] | str:
    if len(raw) > 8192:
        return "UNKNOWN"
    try:
        body = json.loads(raw, object_pairs_hook=unique_object)
        if (
            not isinstance(body, dict)
            or set(body) != {"status", "reason"}
            or not all(isinstance(value, str) for value in body.values())
        ):
            return "UNKNOWN"
        return status, body
    except (ValueError, RecursionError):
        return "UNKNOWN"


def read_health(path: str) -> tuple[int, object] | str:
    conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return parse_health(response.status, response.read(8193))
    except ConnectionRefusedError:
        return "REFUSED"
    except (OSError, http.client.HTTPException, ValueError):
        return "UNKNOWN"
    finally:
        conn.close()


def classify(ready: tuple[int, object] | str, coverage: tuple[int, object] | str) -> str:
    if ready == coverage == "REFUSED":
        return "CONNECTION_REFUSED"
    if ready not in (
        (200, {"status": "ready", "reason": "local_ingestion_only"}),
        (200, {"status": "ready", "reason": "local_delivery_enabled"}),
    ):
        return "UNKNOWN"
    if coverage in (
        (503, {"status": "not_ready", "reason": "reachability_history_gap"}),
        (503, {"status": "not_ready", "reason": "component_history_gap"}),
    ):
        return "COVERAGE_GAP"
    if coverage == (200, {"status": "ok", "reason": "no_recorded_history_gap"}):
        return "NO_RECORDED_GAP"
    return "UNKNOWN"


def observe() -> str:
    return classify(read_health("/health/ready"), read_health("/health/coverage"))


if __name__ == "__main__":
    # Exit success means a classification was returned, not that SIGNUM is healthy.
    print(json.dumps({"state": observe()}))
