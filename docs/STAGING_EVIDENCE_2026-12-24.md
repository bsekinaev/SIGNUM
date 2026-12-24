# SIGNUM — networkless VPS staging evidence (2026-12-24)

**Scope:** approved, short, isolated staging canary. Operator-reported outcome
at 2026-12-24 13:36 UTC (16:36 MSK): **PASS**, `CANARY_RESULT=0`.
No external-facing deployment, no CUDY changes, no provider configuration,
no real gateway or recipient, no external notification. This receipt is
a record of the operator's observed evidence, not a fresh reproduction or
production release approval.

## Exact candidate and provenance

| Field | Verified value |
|---|---|
| Source commit | `ec5f48678527355309a411901bee5890e2d56dd4` |
| Review | [SIGNUM draft PR #35](https://github.com/bsekinaev/SIGNUM/pull/35) |
| Exact CI | [Run #106](https://github.com/bsekinaev/SIGNUM/actions/runs/51593543085), 5/5 PASS |
| CI staging and export | [Docker job](https://github.com/bsekinaev/SIGNUM/actions/runs/51593543085/job/159464519349), PASS |
| Compressed image size | 82,155,619 bytes |
| Compressed image SHA-256 | `c3c10a43dc567fc4a95b254f7cce336b2c636efe422cf09a8f1f832c977245ab` |
| CI classic image ID / raw OCI config SHA-256 | `sha256:7a4e799605f699bb8181fa937b332d617eebc4debc6823da2324fccccbf939d2` |
| VPS containerd target / raw OCI manifest SHA-256 | `sha256:ca1f3ad00a1fdfeff525df964e7c89ef52319fc5c6da69d2cd56cce69256dd30` |
| Runtime platform / engine | linux/amd64, Docker Engine 29.9.2, Compose 5.6.1 |
| OCI chain | exact verified archive, selected raw manifest hash, manifest.config.digest = verified raw config hash; 9/9 layer blobs and ordered uncompressed diff IDs; loaded target, runtime configuration and source revision matched |

The different numerical IDs are expected content-addressed identities at
different levels: CI classic store uses the config digest, the VPS containerd
store uses the OCI manifest digest. The raw manifest references the exact
CI config hash. The archive and layer/config/manifest checks prove binding;
the revision label or equal tags alone would not. See the [cross-store gate](STAGING.md#cross-store-identity-gate-classic-config-digest-vs-oci-target-digest).
The image was loaded from the exact tested CI export, not rebuilt on the VPS.
No change to the Docker storage backend was needed.

## Observed acceptance (one short physical VPS canary)

| Check | Result |
|---|---|
| Approved isolated container only; network mode none / loopback only, no published port / no provider or recipient | PASS |
| Container resource limits and isolation as approved (0.5 CPU, 256 MiB RAM, 64 PID budget, non-root, read-only root) | PASS |
| Real loopback `/health/live`, `/health/ready` local-ingestion-only | PASS |
| Graceful stop of canary only | PASS |
| Offline backup of its isolated SQLite data | `BACKUP_VERIFIED` |
| Storage pressure diagnostics | Categories empty |
| Other three running containers unchanged; existing website and health service HTTP 200 before/after | PASS |
| Canary process result | `CANARY_RESULT=0` |

This establishes physical VPS co-location/isolation and local-health,
shutdown and offline-backup behavior for this **networkless staging package**
only. It does not establish a general soak, resource headroom under normal
production traffic, backup/restore on physical CUDY, production service
restart, WAN path or recipient receipt.

## Acceptance boundaries (do not promote on this evidence)

- **A08 NOT VERIFIED**: direct-CUDY WAN route independence with both VPN
  paths down and protected-client IPv4/IPv6/DNS isolation.
- **A12 NOT VERIFIED**: actual external email receipt on the owner's phone
  without home Wi-Fi, VPN or Telegram. No provider traffic/sends took place.
- **A13 NOT VERIFIED**: independent external monitor of the real deployed
  SIGNUM endpoint/VPS and worker/DB coverage.
- **A17 PARTIAL ONLY**: existing services remained healthy through the
  networkless canary and its own shutdown; production deployment and a
  production SIGNUM-only rollback have not occurred. Do not mark A17 LIVE PASS.
- All other physical/LIVE acceptance remains governed by
  [ACCEPTANCE](ACCEPTANCE.md), [PREFLIGHT](PREFLIGHT.md), and
  [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52).

## Next proposed external synthetic delivery canary (NOT authorized/executed)

The just-qualified package deliberately has no egress and no recipient. Do not
change it in place. Review a new isolated candidate with an explicitly bounded
provider egress boundary, a separate test SQLite volume, no public listener
or existing website/proxy/DNS changes. Keep the synthetic heartbeat loopback
inside that candidate for the first receipt test; there is no need to change
CUDY or expose a public route to prove independent recipient delivery.
Pre-qualify the new candidate in CI/LAB and record exact source/artifacts,
limits, site baseline, isolation, own-service stop/rollback, and TTL. Obtain
explicit owner approval for the specific test window, independent email
provider and single actual recipient, actual send and credentials stored
locally in restricted secret files; never include secret values in Git or logs.
No paid service or real provider registration without separate consent.

1. Provision a distinct synthetic source and fresh test database. Establish
   fresh accepted beats and expected readiness. No production gateway identity
   or data. Confirm clocks/UTC and record the last fresh accepted beat time.
2. Pause **only the synthetic beat sender**; leave WAN, router, site and actual
   observers unchanged. Require REACHABILITY_LOST/UNKNOWN at the configured
   watchdog deadline (100s from last fresh accepted beat, poll within 5s and
   first attempt within 115s under healthy infrastructure),
   not a fabricated WAN/VPN reason. Track the test episode identity and
   detection, first attempt, SMTP acceptance separately. Allow one controlled
   delivery attempt/retry episode; stop on unexpected scope or noise.
3. On the owner's iPhone with Wi-Fi off, mobile data on and VPN off, confirm
   actual inbox receipt and matching episode identity/time, not SMTP 250 or
   Telegram acceptance. If the recipient path is unavailable, A12 BLOCKED.
4. Resume the synthetic source. Require the documented fresh-beat recovery
   evidence and corresponding recovery notification without stale/duplicate
   OPEN claims; capture recipient confirmation. Stop only the candidate,
   remove or preserve only its test state per owner-approved policy, recheck
   the existing service baseline. No real network outage or CUDY fault
   injection. Do not claim real direct WAN path or external meta-monitoring.

This can demonstrate A12 if receipt independently verified; A08 and A13
remain separate approvals/evidence. Any later public HTTPS ingestion,
direct-WAN CUDY sender or independent external observer is a distinct change
with its own review, owner permission, fault qualification and rollback.

## Separate recipient-path observations (2026-12-24, NOT A12)

- A read-only VPS connection to the public Gmail implicit-TLS SMTP endpoint
  on port 465 negotiated TLS 1.3 and received the SMTP 220 greeting. This is
  transport reachability only: no SMTP authentication, sender/recipient,
  DATA transaction or SIGNUM provider send was tested.
- At 13:41:47 UTC (16:41:47 MSK), the owner selected a proposed single Gmail
  test, but canceled app-password setup around 13:43 UTC. No SIGNUM provider
  credential or egress activation was authorized afterward; keep the provider
  unconfigured and do not infer consent for future sends from that selection.
- At 13:43:47 UTC the owner separately approved one ordinary Gmail connector
  self-test. The connected service reported SENT and INBOX, and the owner
  confirmed receipt at 13:44:55 UTC (16:44:55 MSK) after instructions to use
  the phone with Wi-Fi and VPN off and cellular data on. The connector did
  not independently observe the phone's network settings. This is evidence
  of the recipient's ability to see an ordinary test message, not a SIGNUM
  alert or independent end-to-end route qualification.

These observations are separate from the networkless staging canary. There
was no external SIGNUM delivery attempt or actual provider configuration;
no SIGNUM episode identity was correlated. **A12 remains NOT VERIFIED**;
A08/A13 and full A17 remain unchanged. No account/recipient identities,
credentials or raw transport logs are retained in this receipt.
