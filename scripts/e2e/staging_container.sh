#!/usr/bin/env bash
# Synthetic, networkless qualification; never run on a self-hosted runner/VPS.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "$(uname -m)" = x86_64
test "$(git rev-parse HEAD)" = "$SIGNUM_STAGING_SOURCE"
git show --no-patch --format='%H %T' HEAD
docker version --format '{{.Server.Version}}'
docker compose version

stage=$(mktemp -d)
git archive "$SIGNUM_STAGING_SOURCE" | tar -xf - -C "$stage"
cd "$stage"
python3 deploy/staging/check_inputs.py
project="signum-ci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}-$$"
dc() {
    docker compose --project-name "$project" --file deploy/staging/compose.json --profile manual "$@"
}
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
cleanup() {
    rc=$?
    # The unique project has only disposable, synthetic data on this ephemeral runner.
    dc down --timeout 30 --volumes || rc=1
    exit "$rc"
}
trap cleanup EXIT

dc config --quiet
dc build --pull
image="signum-local-staging:$SIGNUM_STAGING_SOURCE"
test "$(docker image inspect "$image" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')" = "$SIGNUM_STAGING_SOURCE"
image_id=$(docker image inspect "$image" --format '{{.Id}}')
printf 'image_id=%s\n' "$image_id"
dc run --rm -T --no-deps --pull never --entrypoint python signum -c \
    'import os,pathlib,socket; p=pathlib.Path("/data"); assert os.getuid()==10001 and os.access(p,os.W_OK) and not list(p.iterdir()); assert {name for _,name in socket.if_nameindex()}=={"lo"}'
dc run --rm -T --no-deps --pull never signum init-db /data/staging.sqlite3
dc up -d --no-build --pull never --wait --wait-timeout 60 signum
cid=$(dc ps -q signum)
test -n "$cid"
test "$(docker inspect "$cid" --format '{{.HostConfig.NetworkMode}}')" = none
test "$(docker inspect "$cid" --format '{{.Config.User}}')" = 10001:10001
test "$(docker inspect "$cid" --format '{{.HostConfig.ReadonlyRootfs}}')" = true
test "$(docker inspect "$cid" --format '{{.Image}}')" = "$image_id"
test "$(docker inspect "$cid" --format '{{.HostConfig.Memory}}')" = 268435456
test "$(docker inspect "$cid" --format '{{.HostConfig.NanoCpus}}')" = 500000000
test "$(docker inspect "$cid" --format '{{.HostConfig.PidsLimit}}')" = 64
test -z "$(docker port "$cid")"
dc exec -T signum python -c \
    'import json,socket,urllib.request; assert {name for _,name in socket.if_nameindex()}=={"lo"}; base="http://127.0.0.1:8000"; assert json.load(urllib.request.urlopen(base+"/health/live", timeout=2))=={"status":"ok","scope":"api_process"}; assert json.load(urllib.request.urlopen(base+"/health/ready",timeout=2))=={"status":"ready","reason":"local_ingestion_only"}; print("STAGING_HTTP_OK")'
dc stop --timeout 30 signum
test "$(docker inspect "$cid" --format '{{.State.Running}}')" = false
exit_code=$(docker inspect "$cid" --format '{{.State.ExitCode}}')
test "$exit_code" = 0 || test "$exit_code" = 143
dc logs --tail 30 signum | grep -F 'Application shutdown complete.'
dc run --rm -T --no-deps --pull never signum backup-db /data/staging.sqlite3 /data/staging-backup.sqlite3
dc run --rm -T --no-deps --pull never signum pressure-status /data/staging.sqlite3
echo STAGING_CONTAINER_OK

# Reuse the already-qualified image ID and existing real SMTP E2E on loopback.
# TLS material is generated on the hosted runner, never included in the image.
fixture_tls="$stage/smtp-tls-fixture"
mkdir -m 0755 "$fixture_tls"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
    -addext subjectAltName=IP:127.0.0.1 \
    -keyout "$fixture_tls/key.pem" -out "$fixture_tls/cert.pem" > /dev/null 2>&1
# Throwaway test-only key, made readable by the non-root container user.
chmod 0444 "$fixture_tls/key.pem" "$fixture_tls/cert.pem"
test "$(docker image inspect "$image" --format '{{.Id}}')" = "$image_id"
docker run --rm --pull never --network none --read-only --init \
    --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges:true \
    --cpus .5 --memory 256m --memory-swap 256m --pids-limit 64 \
    --tmpfs /tmp:size=16m,mode=1777 \
    --mount "type=bind,src=$stage/scripts/e2e,dst=/fixture/scripts/e2e,readonly" \
    --mount "type=bind,src=$fixture_tls,dst=/fixture-tls,readonly" \
    --entrypoint python "$image_id" -c \
    'import os,socket,sys; from pathlib import Path; assert os.getuid()==os.getgid()==10001; assert {name for _,name in socket.if_nameindex()}=={"lo"}; sys.path.insert(0,"/fixture/scripts/e2e"); from smtp_delivery import main; main(Path("/fixture-tls"))'
echo STAGING_SMTP_LOOPBACK_OK

# Export precisely the tested image, not its container, named volume or build context.
artifact="${RUNNER_TEMP:?}/signum-staging-artifact"
mkdir "$artifact"
test "$(docker image inspect "$image" --format '{{.Id}}')" = "$image_id"
test "$(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}')" = linux/amd64
docker image save "$image" | gzip -n > "$artifact/signum-staging-image.tar.gz"
gzip -t "$artifact/signum-staging-image.tar.gz"
(
    cd "$artifact"
    sha256sum signum-staging-image.tar.gz > SHA256SUMS
    sha256sum -c SHA256SUMS
    split -b 24M -d -a 2 signum-staging-image.tar.gz part-
    shopt -s nullglob
    parts=(part-*)
    test "${#parts[@]}" = 4
    for part in part-00 part-01 part-02 part-03; do
        size=$(stat -c %s "$part")
        test "$size" -gt 0
        test "$size" -le 25165824
    done
    sha256sum part-00 part-01 part-02 part-03 > PARTS.sha256
    sha256sum -c PARTS.sha256
    test "$(cat part-00 part-01 part-02 part-03 | sha256sum | cut -d ' ' -f 1)" = "$(cut -d ' ' -f 1 SHA256SUMS)"
    IMAGE_ID="$image_id" IMAGE_REF="$image" python3 - <<'PY'
import json
import os
from pathlib import Path

metadata = {
    "schema_version": 1,
    "scope": "networkless_synthetic_staging",
    "source_sha": os.environ["SIGNUM_STAGING_SOURCE"],
    "image_id": os.environ["IMAGE_ID"],
    "image_ref": os.environ["IMAGE_REF"],
    "platform": "linux/amd64",
    "python_image": os.environ["SIGNUM_STAGING_PYTHON_IMAGE"],
    "uv_image": os.environ["SIGNUM_STAGING_UV_IMAGE"],
    "archive_sha256": Path("SHA256SUMS").read_text().split()[0],
    "archive_bytes": Path("signum-staging-image.tar.gz").stat().st_size,
    "parts": [
        {"file": file, "bytes": Path(file).stat().st_size, "sha256": digest}
        for digest, file in (line.split() for line in Path("PARTS.sha256").read_text().splitlines())
    ],
}
Path("IMAGE.json").write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
print(json.dumps(metadata, sort_keys=True))
PY
)
