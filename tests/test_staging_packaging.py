"""The local-only staging package must never imply production acceptance."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "deploy" / "staging"


def staging_service() -> dict[str, Any]:
    assert (PACKAGE / "compose.json").is_file(), "staging manifest missing"
    manifest = json.loads((PACKAGE / "compose.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"services", "volumes"}
    assert manifest["volumes"] == {"staging-data": {}}
    assert set(manifest["services"]) == {"signum"}
    service: dict[str, Any] = manifest["services"]["signum"]
    return service


def test_staging_is_explicit_and_networkless() -> None:
    service = staging_service()
    assert service["profiles"] == ["manual"]
    assert service["network_mode"] == "none"
    assert service["restart"] == "no"
    assert "ports" not in service
    assert "privileged" not in service
    assert "depends_on" not in service
    assert {"env_file", "secrets", "configs", "devices", "pid", "ipc"}.isdisjoint(service)
    assert service["environment"] == {
        "SIGNUM_ENVIRONMENT": "test",
        "SIGNUM_ENABLE_LOCAL_INGEST": "true",
        "SIGNUM_DATABASE_PATH": "/data/staging.sqlite3",
    }


def test_staging_has_isolated_storage_and_bounded_resources() -> None:
    service = staging_service()
    assert service["user"] == "10001:10001"
    assert service["read_only"] is True
    assert service["init"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["volumes"] == ["staging-data:/data"]
    assert service["tmpfs"] == ["/tmp:size=16m,mode=1777"]
    assert service["mem_limit"] == service["memswap_limit"] == "256m"
    assert service["cpus"] == 0.5
    assert service["pids_limit"] == 64
    assert service["stop_grace_period"] == "30s"
    assert service["logging"] == {
        "driver": "local",
        "options": {"max-size": "10m", "max-file": "2"},
    }


def test_staging_uses_same_runtime_and_lock() -> None:
    service = staging_service()
    assert service["command"] == ["serve"]
    assert service["pull_policy"] == "never"
    assert service["build"]["args"] == {
        "PYTHON_IMAGE": "${SIGNUM_STAGING_PYTHON_IMAGE:?required digest pin}",
        "UV_IMAGE": "${SIGNUM_STAGING_UV_IMAGE:?required digest pin}",
        "SOURCE_SHA": "${SIGNUM_STAGING_SOURCE:?required source SHA}",
    }
    dockerfile = (PACKAGE / "Dockerfile").read_text(encoding="utf-8")
    assert "uv lock --check" in dockerfile
    assert "uv sync --locked --no-dev --no-install-project" in dockerfile
    assert "COPY src/ src/" in dockerfile
    assert 'ENTRYPOINT ["python", "-m", "signum"]' in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "0.10.0" in dockerfile


def test_build_context_excludes_runtime_and_credentials_by_default() -> None:
    assert (ROOT / ".dockerignore").is_file(), "build context guard missing"
    patterns = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert patterns[0] == "**"
    assert set(patterns[1:]) == {
        "!pyproject.toml",
        "!uv.lock",
        "!.python-version",
        "!README.md",
        "!src/",
        "!src/**",
        "!deploy/",
        "!deploy/staging/",
        "!deploy/staging/Dockerfile",
    }


def test_input_guard_requires_exact_official_digest_pins() -> None:
    script = PACKAGE / "check_inputs.py"
    assert script.is_file(), "input verification missing"
    valid = {
        "SIGNUM_STAGING_SOURCE": "a" * 40,
        "SIGNUM_STAGING_PYTHON_IMAGE": "python:3.13.5-slim-bookworm@sha256:" + "b" * 64,
        "SIGNUM_STAGING_UV_IMAGE": "ghcr.io/astral-sh/uv:0.10.0@sha256:" + "c" * 64,
    }
    # Digests here are synthetic format fixtures, not image identities.
    cases = [
        ("SIGNUM_STAGING_SOURCE", "main"),
        ("SIGNUM_STAGING_PYTHON_IMAGE", "python:3.13-slim"),
        ("SIGNUM_STAGING_PYTHON_IMAGE", "mirror/python:3.13.5-slim-bookworm@sha256:" + "b" * 64),
        ("SIGNUM_STAGING_UV_IMAGE", "ghcr.io/astral-sh/uv:latest@sha256:" + "c" * 64),
        ("SIGNUM_STAGING_UV_IMAGE", ""),
    ]
    baseline = subprocess.run(
        [sys.executable, str(script)], env=os.environ | valid, capture_output=True, check=False
    )
    assert baseline.returncode == 0
    assert baseline.stdout == b"STAGING_INPUTS_OK\n" or baseline.stdout == b"STAGING_INPUTS_OK\r\n"
    for field, malformed in cases:
        result = subprocess.run(
            [sys.executable, str(script)],
            env=os.environ | valid | {field: malformed},
            capture_output=True,
            check=False,
        )
        assert result.returncode == 2, field
        assert b"STAGING_INPUTS_OK" not in result.stdout
        assert field.encode() in result.stderr


def test_hosted_ci_boundary_cannot_be_a_vps_deployment() -> None:
    script = ROOT / "scripts" / "e2e" / "staging_container.sh"
    assert script.is_file(), "hosted Docker qualification missing"
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "staging-container:" in workflow
    assert "bash scripts/e2e/staging_container.sh" in workflow
    assert "RUNNER_ENVIRONMENT" in script.read_text(encoding="utf-8")
    assert "github-hosted" in script.read_text(encoding="utf-8")


def test_ephemeral_artifact_contains_only_the_qualified_image() -> None:
    script = (ROOT / "scripts" / "e2e" / "staging_container.sh").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'docker image save "$image" | gzip -n' in script
    assert script.index("STAGING_CONTAINER_OK") < script.index("docker image save")
    assert "sha256sum signum-staging-image.tar.gz > SHA256SUMS" in script
    assert "docker image push" not in script
    assert "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02" in workflow
    assert "retention-days: 3" in workflow
    assert "signum-staging-artifact/IMAGE.json" in workflow


def test_artifact_parts_fit_connector_limit_and_are_independently_addressable() -> None:
    script = (ROOT / "scripts" / "e2e" / "staging_container.sh").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "split -b 24M -d -a 2" in script
    assert "PARTS.sha256" in script
    assert "cat part-00 part-01 part-02 part-03" in script
    assert "signum-staging-manifest-" in workflow
    for part in range(4):
        assert f"signum-staging-part-{part:02d}-" in workflow
        assert f"signum-staging-artifact/part-{part:02d}" in workflow
    assert "signum-staging-artifact/signum-staging-image.tar.gz" not in workflow


def test_container_delivery_uses_exact_qualified_image_without_egress() -> None:
    script = (ROOT / "scripts/e2e/staging_container.sh").read_text(encoding="utf-8")
    start = script.index("docker run --rm --pull never --network none")
    end = script.index("STAGING_SMTP_LOOPBACK_OK", start)
    call = script[start:end]
    assert " --read-only " in call
    assert "--user 10001:10001" in call
    assert '--entrypoint python "$image_id"' in call
    assert "dst=/fixture/scripts/e2e,readonly" in call
    assert "dst=/fixture-tls,readonly" in call
    assert 'main(Path("/fixture-tls"))' in call
    assert "socket.if_nameindex()" in call
    assert "--privileged" not in call and "--publish" not in call
    assert "SIGNUM_EMAIL_SECRET_FILE" not in call
    assert script.index("STAGING_SMTP_LOOPBACK_OK") < script.index("docker image save")


def test_fixture_not_in_runtime_build_context() -> None:
    dockerfile = (PACKAGE / "Dockerfile").read_text(encoding="utf-8")
    assert "smtp_delivery.py" not in dockerfile
    assert "fixture-tls" not in dockerfile
    assert "scripts/" not in (ROOT / ".dockerignore").read_text(encoding="utf-8")
