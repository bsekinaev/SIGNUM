# Networkless container qualification (staging only)

**Status: exact-archive networkless staging canary PASS on CI and approved VPS, 2026-12-24.** See the [sanitized evidence receipt](STAGING_EVIDENCE_2026-12-24.md). This package is a manual, local-only
candidate for SNT-000A and the isolation subset of A17, not a production deployment. The existing production
ingestion guard remains in effect; the CLI starts only 127.0.0.1:8000 inside the
container. The container has no external network, no published port, no provider
configuration or secrets, no restart policy, and no CUDY/site dependency.
Do not connect it to the shared site proxy, firewall, DNS, production DB, actual
gateway or recipient. Local staging cannot demonstrate A08/A12/A13/A17 LIVE.

## Gate 0 — before running anything on a real VPS

Obtain explicit owner approval for the particular machine and a **read-only**
SNT-000A inventory. Review supported Docker Engine/Compose versions, Linux
architecture, image provenance and available CPU, RAM, disk/inodes, existing
published services and baseline website reachability, backup policy and Docker
networking. Stop on uncertainty/low headroom. No package install, firewall,
proxy, DNS, certificate or site changes. Docker must already be available; don't
install it on the production VPS as part of this test. Docker's initial setup
can affect host networking. Do not copy real credentials, DBs or private
runtime configuration into the staging context.

First qualify the candidate on an isolated Linux Docker host (CI/LAB). Repeat on
a VPS only with a separate affirmative decision, after a baseline and rollback
review. Record UTC, exact SHA, Docker/Compose versions, architecture, digest
pins, image ID, results classified CI/LAB/LIVE; sanitize records.

## Exact hosted candidate build inputs

For Linux/amd64, the official public registry manifest index bodies fetched on
2026-12-24 had verified SHA-256 values, and the Linux/amd64 child descriptors
below were selected. The hosted CI job uses these exact child digests; only
build-time dependency downloads and public image pulls may use networking.
At runtime `network_mode: none` and no host port are mandatory. No registry
publish, artifact with credentials, provider sends or VPS action is part of CI.

- `python:3.13.18-slim-bookworm@sha256:2250ab58be81eeb3fc8bf1aed26c0cf3f3067a82646d2d769e032613e7432d7f`
- `ghcr.io/astral-sh/uv:0.10.0@sha256:be9de3400e4a2046a9de5b065d2128284bf848ff857326bfc4dd372fc2c22639`

The manifest digest pins establish image identity, not security attestation.
The staged container smoke is intentionally a separate job on a GitHub-hosted
runner, not a workflow deployment; record its exact-SHA result before proposing
a VPS repetition. The owner still must approve VPS use.

## Gate 1 — clean source, immutable inputs

Select the **approved exact candidate commit**, not a moving branch/tag.
The commands below are Bash on the approved isolated Linux Docker machine.
The three environment values must be supplied by the operator; no defaults or
real credential values are accepted. Inspect official *python* patch-version
3.13 slim-bookworm and *ghcr.io/astral-sh/uv:0.10.0* manifest digests for the
target architecture using the official registry, e.g.
`docker buildx imagetools inspect <official image:tag>` (network access only
with approval). Record the real immutable digest; the input checker validates
syntax/allowlisted name, **not registry identity or image trust**. Do not guess
digest strings; choose platform/patch supported by the lock file and verify
the actual running Python/uv versions. An approved build may download locked
dependency artifacts; no application traffic is permitted.

```bash
set -euo pipefail
# Set SIGNUM_STAGING_SOURCE to the full 40-hex reviewed commit.
# Set SIGNUM_STAGING_PYTHON_IMAGE to python:3.13.<patch>-slim-bookworm@sha256:<digest>
# Set SIGNUM_STAGING_UV_IMAGE to ghcr.io/astral-sh/uv:0.10.0@sha256:<digest>
export SIGNUM_STAGING_SOURCE SIGNUM_STAGING_PYTHON_IMAGE SIGNUM_STAGING_UV_IMAGE
test "$(git rev-parse --verify "${SIGNUM_STAGING_SOURCE}^{commit}")" = "$SIGNUM_STAGING_SOURCE"
git show --no-patch --format='%H %T' "$SIGNUM_STAGING_SOURCE"
STAGE=$(mktemp -d)
git archive "$SIGNUM_STAGING_SOURCE" | tar -xf - -C "$STAGE"
cd "$STAGE"
python3 deploy/staging/check_inputs.py
# Archive checkout prevents untracked or ignored local secrets in context.
PROJECT="signum-stage-$(date -u +%Y%m%d%H%M%S)-$$"
dc() { docker compose --project-name "$PROJECT" --file deploy/staging/compose.json --profile manual "$@"; }
# Refuse any existing project objects rather than reuse their storage.
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")"
test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$PROJECT")"
dc config --quiet
dc build --pull
IMAGE="signum-local-staging:$SIGNUM_STAGING_SOURCE"
test "$(docker image inspect "$IMAGE" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')" = "$SIGNUM_STAGING_SOURCE"
docker image inspect "$IMAGE" --format '{{.Id}}'
```

The version/lock checks run during build using the exact pinned uv CLI.
The application runs directly from the archived source through `python -m
signum` with locked dependencies, avoiding an unpinned project build backend.
Record the image ID. Do not run `compose up --build` or change the image in-place
during a canary. Do not use global Docker prune or stop unrelated services.
On production-connected hosts even the isolated build needs approval, resource
budget and existing website baseline; prefer transferring a qualified image
from the isolated build machine and verifying its identity before use.

## Cross-store identity gate: classic config digest vs OCI target digest

Docker's classic single-platform store identifies an image by the config JSON
digest. Docker's containerd store identifies it by the OCI manifest/index
target digest; this is the default for fresh Engine 29+ installations, not
necessarily for upgraded systems. Equal tag/revision labels alone are not
an identity proof. See [Docker's storage documentation](https://docs.docker.com/engine/storage/containerd/),
[Moby's explanation of the ID difference](https://github.com/moby/moby/issues/51934)
and the [OCI descriptor API additions](https://docs.docker.com/engine/release-notes/28/).

Before transfer/load, independently verify the full CI artifact provenance
and compressed archive hash. On the isolated transfer machine (not the small
shared VPS), inspect the archive as data, without executing or extracting
arbitrary paths. Record only sanitized identities:

1. Require one reviewed image reference/target platform, no ambiguous
   extra images or descriptor paths. Bind the Docker archive manifest's config
   entry to the expected CI config digest; sha256 the actual config JSON bytes.
2. For the OCI layout, verify the selected manifest descriptor's digest and
   byte length against the actual manifest bytes, then verify its referenced
   config descriptor/hash/size matches the same config whose hash equals the
   CI config ID. Require linux/amd64 as intended, exact revision label, and
   matching runtime config. If target is an index rather than a single
   manifest, require a separately reviewed unambiguous platform-selection
   proof; do not treat an index digest as the platform manifest.
3. Verify every ordered manifest layer descriptor against its blob: hash
   exact stored bytes and validate length/media type; compute each ordered
   uncompressed layer-tar SHA-256 according to its declared encoding and
   compare with the config's ordered rootfs.diff_ids. Refuse unsupported
   encoding, omissions, repeats that fail the ordered comparison, malformed
   descriptors or hash/size mismatch. Record expected vs actual count.
4. On the approved target after loading only this image, use read-only Docker
   info/inspect to establish which image store is active. Check target platform,
   revision, runtime config, and complete ordered RootFS diff-ID list against
   the verified config. Classic: require loaded .Id = verified config digest.
   Tested containerd single-manifest target: require .Id and .Descriptor.digest
   equal the verified OCI manifest digest; descriptor media type/size must
   match, and the digest-qualified reference must resolve to that same target.
   The OCI manifest's config.digest must equal the independently verified CI
   config digest. RepoDigest and revision corroborate this, never replace it.
   Do not switch stores, pull, rebuild, retag or replace the reviewed image to
   make displayed IDs equal. Set `VERIFIED_HOST_IMAGE_ID` only after all checks
   succeed; it is the observed content-addressed target identity, not an
   assumed CI ID. Set `VERIFIED_STORE_KIND` to `classic` or
   `containerd-manifest` based on the verified store. For containerd also set
   `VERIFIED_HOST_MANIFEST_DIGEST` to the verified platform manifest digest
   (not a label or a digest obtained only from the loaded tag). Any unexplained
   discrepancy = STOP.
5. Recheck exact tag resolution against that saved host identity before every
   start; use `--no-build --pull never`. For the containerd store additionally
   require `docker inspect "$CID" --format '{{json .ImageManifestDescriptor}}'`
   to identify the same verified platform-specific manifest on the running
   container. Classic may not expose that field; verify the container .Image
   equals the config ID. In both paths require verified platform/revision,
   network, user, limits and local-only health, and compare the existing site
   baseline before and after the canary. Missing/ambiguous identity or scope
   evidence = STOP, stop only this candidate service if already started.

This explicit equivalence check preserves the exact image gate across storage
representations; it does not permit a different config, layer, manifest,
platform or image. Do not copy raw Docker output with host paths or IDs of
unrelated containers into shared reports.

## Gate 2 — one-shot opt-in canary, isolated only

Use the **same shell/project** from Gate 1. Create a fresh DB only inside the
new project's named volume. Before initializing, verify the mounted directory
is writable by the non-root service, with no imported database. Never mount a
host directory. A failed initialization is a STOP, not a reason to run as root
or chmod shared storage. Volume capacity is not capped; keep this a short
manual canary with monitored disk and explicit stop, not an unattended soak.
Memory 256 MiB, 0.5 CPU, 64 PIDs and 20 MiB approximate rotated log budget are
initial LAB limits, not VPS capacity evidence.

```bash
# Fail before creating any container if the identity gate has not passed.
: "${VERIFIED_HOST_IMAGE_ID:?verified host identity required}"
: "${VERIFIED_STORE_KIND:?verified image store required}"
case "$VERIFIED_STORE_KIND" in
  classic) ;;
  containerd-manifest)
    : "${VERIFIED_HOST_MANIFEST_DIGEST:?verified OCI manifest required}"
    test "$VERIFIED_HOST_IMAGE_ID" = "$VERIFIED_HOST_MANIFEST_DIGEST"
    test "$(docker image inspect "$IMAGE" --format '{{.Descriptor.Digest}}')" = "$VERIFIED_HOST_MANIFEST_DIGEST"
    ;;
  *) echo 'Unknown image store: STOP' >&2; exit 1 ;;
esac
test "$(docker image inspect "$IMAGE" --format '{{.Id}}')" = "$VERIFIED_HOST_IMAGE_ID"
# Explicit prebuilt image, no pull or --build, no service dependencies.
dc run --rm -T --no-deps --pull never --entrypoint python signum -c \
  'import os,pathlib; p=pathlib.Path("/data"); assert os.getuid()==10001 and os.access(p,os.W_OK) and not list(p.iterdir())'
dc run --rm -T --no-deps --pull never signum init-db /data/staging.sqlite3
test "$(docker image inspect "$IMAGE" --format '{{.Id}}')" = "$VERIFIED_HOST_IMAGE_ID"
dc up -d --no-build --pull never --wait --wait-timeout 60 signum
CID=$(dc ps -q signum)
test -n "$CID"
test "$(docker inspect "$CID" --format '{{.HostConfig.NetworkMode}}')" = none
test "$(docker inspect "$CID" --format '{{.Config.User}}')" = 10001:10001
test "$(docker inspect "$CID" --format '{{.HostConfig.ReadonlyRootfs}}')" = true
test "$(docker inspect "$CID" --format '{{.Image}}')" = "$VERIFIED_HOST_IMAGE_ID"
test "$(docker image inspect "$IMAGE" --format '{{.Id}}')" = "$VERIFIED_HOST_IMAGE_ID"
if test "$VERIFIED_STORE_KIND" = containerd-manifest; then
  test "$(docker inspect "$CID" --format '{{.ImageManifestDescriptor.Digest}}')" = "$VERIFIED_HOST_MANIFEST_DIGEST"
fi
test "$(docker inspect "$CID" --format '{{.HostConfig.Memory}}')" = 268435456
test "$(docker inspect "$CID" --format '{{.HostConfig.NanoCpus}}')" = 500000000
test "$(docker inspect "$CID" --format '{{.HostConfig.PidsLimit}}')" = 64
test -z "$(docker port "$CID")"
dc exec -T signum python -c \
  'import json,urllib.request; base="http://127.0.0.1:8000"; assert json.load(urllib.request.urlopen(base+"/health/live", timeout=2))=={"status":"ok","scope":"api_process"}; assert json.load(urllib.request.urlopen(base+"/health/ready",timeout=2))=={"status":"ready","reason":"local_ingestion_only"}; print("STAGING_HTTP_OK")'
```

Only loopback health readiness and isolation are tested here. A fresh canary
has no provisioned gateway and sends no message. It does not imply historical
coverage, real WAN, provider acceptance, inbox delivery, external monitoring
or production readiness. Detailed LAN/TLS and synthetic incident E2E remain
separate. Record results. Compare required site baseline without changing it if
the owner separately approves VPS repetition.

## Gate 3 — stop, evidence and rollback

```bash
dc stop --timeout 30 signum
test "$(docker inspect "$CID" --format '{{.State.Running}}')" = false
EXIT=$(docker inspect "$CID" --format '{{.State.ExitCode}}')
# Uvicorn may re-raise SIGTERM even after completing shutdown.
test "$EXIT" = 0 || test "$EXIT" = 143
dc logs --tail 30 signum | grep -F 'Application shutdown complete.'
# Verified offline backup acquires the same DB owner lock, and checks SQLite integrity.
dc run --rm -T --no-deps --pull never signum backup-db /data/staging.sqlite3 /data/staging-backup.sqlite3
dc run --rm -T --no-deps --pull never signum pressure-status /data/staging.sqlite3
dc down --timeout 30
```

Record whether an orderly SIGTERM completed within the grace period; a SIGKILL/forced exit, missing graceful shutdown log, failed offline backup
or unconfirmed process stop is a failed canary. The named staging volume
is intentionally retained. Delete only the newly created and explicitly
verified test resource after evidence retention is approved, never shared
storage; no automatic deletion, global prune, or real DB restoration. If
commands fail, stop only this project's service, keep logs/state privately,
verify it is stopped and existing services remain unchanged. Do not touch the
site host's proxy or certificates. Staging rollback is the removal of its
service and networkless container; no version/data-plane change. An
actual deployment would also require an independently reviewed restore plan.

After isolated qualification, obtain separate approval for any externally
reachable HTTPS endpoint, scoped direct CUDY heartbeat path, egress provider
setup and a real recipient. A synthetic source can be paused/resumed in a
separate approved external-delivery environment; compare event ID, detection,
provider acceptance and actual receipt on the owner's mobile connection
(Wi-Fi off, mobile data on, VPN off). Do not disconnect the household's WAN.
The no-egress package deliberately cannot conduct that test. See
[ACCEPTANCE](ACCEPTANCE.md), [PREFLIGHT](PREFLIGHT.md), and
[HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52).

## Optional transfer of the CI-qualified image (no VPS build)

The separate hosted smoke job exports only its successfully tested
`signum-local-staging:<exact SHA>` image, using `docker image save | gzip -n`.
The gzip archive is split into **four separate** artifacts of no more than
24 MiB raw bytes each, with a fifth small manifest artifact (three-day
retention). This is compatible with a 32 MiB connector materialization cap.
The job verifies each part and byte-for-byte reconstruction before upload.
If the archive ever requires a different number of parts, the job fails
closed and the upload plan must be reviewed. No redundant monolithic artifact
is uploaded. Only the image is saved: NOT its container, SQLite volume, host
state or runtime credentials. No registry publish.

Require the entire exact CI run's success, not just artifact availability.
Download the four separately named ZIPs and manifest of the SAME full source
SHA from the same run using authorized GitHub Actions access. Verify each ZIP
against its independently recorded GitHub artifact digest when available.
Extract only the expected files into a dedicated new local staging directory
(`part-00` through `part-03`, `SHA256SUMS`, `PARTS.sha256`, `IMAGE.json`).
Reject unexpected paths, duplicates, truncated or mixed-run artifacts. Compare
the manifest with the independently recorded exact CI job result. Reconstruct
and verify locally before transfer; no parts or ZIPs need be copied to the
VPS, only the checked gzip and full checksum/metadata. On a suitable approved
local Linux machine:
```bash
sha256sum -c PARTS.sha256
cat part-00 part-01 part-02 part-03 > signum-staging-image.tar.gz
sha256sum -c SHA256SUMS
gzip -t signum-staging-image.tar.gz
python3 -m json.tool IMAGE.json
```
Compare part/checksum data, archive SHA/size, exact source_sha, image_id,
image_ref, linux/amd64 and two base-image digests with the successful CI log.
Verify gzip hash and size again after copying to the approved VPS. Treat
expired/mismatched or incomplete artifacts as STOP.

Instead of the build portion of Gate 1 on the VPS, with approved owner scope,
from a dedicated staging directory holding the verified gzip/metadata:
```bash
sha256sum -c SHA256SUMS
gzip -t signum-staging-image.tar.gz
python3 -m json.tool IMAGE.json
# Before load, check disk headroom and that the exact tag is not already in use.
docker image load -i signum-staging-image.tar.gz
# Inspect the loaded tag; apply the cross-store identity gate above.
# Docker containerd targets may be manifest digests, while the CI classic
# image ID is the config digest. Require the proven binding, not equality
# between unlike digest types. Inspect .Descriptor when exposed by the store.
docker image inspect "signum-local-staging:$SIGNUM_STAGING_SOURCE" \
  --format '{{.Id}} {{.Os}}/{{.Architecture}} {{ index .Config.Labels "org.opencontainers.image.revision" }} {{json .Descriptor}}'
# Do not proceed until VERIFIED_HOST_IMAGE_ID is set from the verified host target.
```
Use Gate 1's clean exact source archive, input validation, fresh unique project
and `dc config --quiet`; do not run the build again. Then follow Gates 2–3 using
`--pull never`. Loading the image changes the local Docker image store and
consumes disk/CPU briefly; it requires scope-specific permission and a new site
baseline. No site/proxy/route/credential changes. Keep expiry and artifact
retention in mind; do not broaden access to recover an expired artifact.

## Packaged SMTP/TLS wiring (hosted LAB candidate)

The previous networkless package at `ec5f48678527355309a411901bee5890e2d56dd4`
passed [CI #106, all five jobs](https://github.com/bsekinaev/SIGNUM/actions/runs/51593543085).
The next gate reuses the already existing `scripts/e2e/smtp_delivery.py`
DEL-E2E-01..06 tests in a separate disposable **networkless** container on
the GitHub-hosted runner, before exporting that job's qualified image ID.
It is not a new provider, deployment target or live sender.

The runner generates an ephemeral self-signed loopback TLS certificate and
throwaway key. The only host inputs mounted into the test container are
the read-only E2E scripts and that synthetic TLS fixture. No actual
credentials, existing DB, service volume or external network are mounted.
The same non-root UID/GID 10001, read-only root filesystem, dropped
capabilities, resource limits and loopback-only network apply. Existing
runtime files, Dockerfile, lock, Compose manifest and production ingestion
guard are unchanged. The source revision label tracks the current candidate;
the existing image is not rebuilt as a special testing image, and these
fixtures are excluded from the exported build context and archive.

The test exercises actual installed CLI ingestion, restricted synthetic
SMTP config created in a new temporary directory, supervised SMTP/TLS
connection to the loopback sink, 451/backoff and acceptance, independent
database ownership, recovery and graceful shutdown. The runner's
`STAGING_SMTP_LOOPBACK_OK` is emitted only after the existing six
DEL-E2E assertions complete. The exact PR #37 candidate
`449f6ff30d92c78a6f950ea639050e14f1c2c128` passed [CI #109](https://github.com/bsekinaev/SIGNUM/actions/runs/51597695182)
(all five jobs), including [the hosted image job](https://github.com/bsekinaev/SIGNUM/actions/runs/51597695182/job/159478417587)
with DEL-E2E-01..06 and `STAGING_SMTP_LOOPBACK_OK`. Host E2E and static
checks do not substitute for this packaged result. The integrated candidate
requires its own exact-SHA CI; the earlier VPS receipt applies only to its
identified PR #35 archive.

This validates packaged wiring only. Actual Gmail/Telegram credentials,
external egress, provider acceptance and inbox/mobile delivery are not
tested or authorized by this fixture. Do not enable production ingestion,
publish an ingress port, or change CUDY/site/VPS to run this gate.
