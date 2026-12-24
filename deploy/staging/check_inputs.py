"""Refuse floating/unknown inputs before building the local-only staging package."""

import os
import re
import sys

PATTERNS = {
    "SIGNUM_STAGING_SOURCE": r"[0-9a-f]{40}",
    "SIGNUM_STAGING_PYTHON_IMAGE": r"python:3\.13\.[0-9]+-slim-bookworm@sha256:[0-9a-f]{64}",
    "SIGNUM_STAGING_UV_IMAGE": r"ghcr\.io/astral-sh/uv:0\.10\.0@sha256:[0-9a-f]{64}",
}

if __name__ == "__main__":
    for key, pattern in PATTERNS.items():
        if re.fullmatch(pattern, os.environ.get(key, "")) is None:
            print(f"Invalid or missing {key}; see the staging runbook", file=sys.stderr)
            sys.exit(2)
    print("STAGING_INPUTS_OK")
