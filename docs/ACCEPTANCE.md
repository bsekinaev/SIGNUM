# Приёмка SIGNUM 0.1
Статус всех проверок ниже: NOT_TESTED. Фиксировать exact source SHA, версии окружений, дату UTC, expected/actual, доказательства без секретов, PASS/FAIL/BLOCKED/NOT_TESTED. CI, VM, LAB, LIVE не взаимозаменяемы.

| ID | Проверка | Уровень |
|---|---|---|
| A01 | Clean install from lock, lint/typecheck/unit/smoke | CI |
| A02 | Valid schema/auth, oversized/invalid/version rejection | CI |
| A03 | Duplicate/conflicting seq, stale session, delayed replay, lost ACK | CI |
| A04 | Concurrent heartbeat/deadline, clock jumps, restart and gaps | CI |
| A05 | DB busy/full/corrupt, atomic incident/outbox, worker SIGKILL | CI/LAB |
| A06 | Stale repeated samples do not count as new failures or OK | CI/LAB |
| A07 | MAIN down, Torrent up; both down; Xray down with WAN up | VM/LAB |
| A08 | Direct heartbeat proven independent; no protected client leak IPv4/IPv6/DNS | LAB |
| A09 | WAN/power loss and endpoint failure: external loss alert, cause unknown | LAB |
| A10 | Recovery restores reachability only; closed episode catch-up | CI/LAB |
| A11 | Telegram 429/5xx/401, SMTP errors, retry and ambiguous acceptance | CI/LAB |
| A12 | Actual email receipt on mobile without home network/VPN/Telegram | LIVE |
| A13 | Independent monitor detects API/worker/DB/VPS outage | LAB/LIVE |
| A14 | Maintenance TTL, reboot, credential rotation, restored DB | CI/LAB |
| A15 | Multi-gateway isolation, no secrets, no remote command | CI/LAB |
| A16 | Agent absent/off/crash does not affect CUDY data plane; safe installation/rollback | VM/LAB |
| A17 | Existing site baseline vs after deployment; SIGNUM-only rollback | LIVE |
| A18 | Backup/restore with SQLite WAL, retention, bounded resource use | LAB |
| A19 | Measured timing, jitter, false alarms, CPU/RAM/flash/network/DB size | LAB/LIVE |
| A20 | Soak 7–14d proposed, coverage and gaps documented | LIVE |

Preliminary timing target: deadline 100s since last fresh accepted heartbeat; watchdog <=5s and first attempt <=115s healthy infrastructure. No claim of recipient delivery latency. Report detection vs provider acceptance vs actual receipt separately.
Production fault injection prohibited without owner-approved safe procedure; destructive faults only isolated LAB. No release until critical gates passed, owner GO, compatible CUDY evidence and documented limitations. A delayed catch-up is not equivalent to independent alarm. If direct route or independent recipient path fails, feature BLOCKED. No false PASS from mocks. [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52).


## System E2E gate (owner requirement 03.12.2026)

Unit count and TestClient integration do not establish end-to-end readiness. New mandatory release evidence: independent real process/socket tests using the installed CLI, unmodified watchdog deadlines, file-backed SQLite and an isolated temporary database. Run `uv run --locked python scripts/e2e/system.py` on an isolated machine with loopback port 8000 free. Dedicated CI job records exact source and JSON PASS records. A failed or missing system job blocks promotion; branch protection itself must be configured separately.

| ID | Real boundary | Evidence required |
|---|---|---|
| E2E-01 | CLI init/provision, Uvicorn, actual TCP readiness | fresh isolated DB |
| E2E-02 | invalid token/body through TCP | 401/413/400, no last_seen |
| E2E-03 | exact replay/conflict | duplicate does not refresh, conflict 409 |
| E2E-04 | distinct synthetic source samples over HTTP | actual component incidents + outbox |
| E2E-05 | recovery through HTTP | obsolete OPEN coalesced, recovery queued |
| E2E-06 | no heartbeat for real 100 seconds | watchdog alone commits LOST, measured 100–105s since last accepted heartbeat |
| E2E-07 | actual server process kill and restart | old session rejected, same episode, two fresh beats recover, integrity checks |

This is server system E2E through durable outbox, not full physical E2E: gateway source is synthetic, HTTP is loopback, real provider workers not wired, no Telegram/SMTP external receipt. All initial statuses NOT_TESTED until exact-SHA run finishes. Next boundaries: real supervised workers against local network test services; native CUDY agent against server over TLS; isolated physical router with real WAN/MAIN/Torrent failure; external provider receipt with mobile VPN disabled; VPS/site isolation and rollback. Do not equate any previous unit or smoke PASS with these gates. No production fault injection.


## INT-001 checkpoint — 04.12.2026
Candidate SIGNUM `dbc83aeaecf1529d7b4f864c0bd5cddfaa2d1d98`, CI #51 4/4 SUCCESS, E2E-01..07 PASS, measured LOST 101991 ms, merged PR #21 at `4fd3022417006fbbaad9cbaa644b53710b220ffd`. CUDY offline projection PR #57 CI #459 18/18 SUCCESS, merged at `7574ffc18e7bce13c2b7d3350572b4bf13853ce4`. Main CI verification separate. No hardware or actual provider delivery claim. See [runtime](RUNTIME.md) for INT-002.


## INT-002 / INT-003 checkpoint — 07.12.2026
SIGNUM PR #22 merged at `3a69ed124bee702aa56c64dbcd3f2cca011385bd` after exact CI #56 4/4 SUCCESS. System E2E 7/7, LOST 100057 ms; local SMTP/TLS delivery E2E 6/6 PASS, real 451/backoff/receipt/recovery and process owner exclusion. CUDY main CI #460 SUCCESS. New mixed-channel network qualification uses the real Telegram adapter through a test-only loopback HTTPS connection subclass, a separate local SMTP/TLS sink, real 429 wait, dropped HTTP ACK, actual duplicate receipt, recovery, TLS hostname rejection and independent Email. No runtime host override, no real provider account, no external traffic. Candidate results pending. Actual recipient receipt remains LIVE; whole-process/descendant fault and network hang scenarios remain open.


## INT-003 network fault qualification — 07.12.2026
PR #23 merged at `6bfc573f7aa04b7ccc211790cd15eaab7c35d4a7`; exact CI #59 SUCCESS, 18 system cases including mixed network E2E 5/5, measured Retry-After 18748 ms (18s instruction), LOST 100038 ms. New Linux delivery fault gate uses a real HTTPS sink that trickles an incomplete ACK every second, so socket inactivity timeout cannot substitute for supervisor deadline, and a separate test sends SIGKILL to a verified test-owned provider child only. It checks actual process reaping, UNKNOWN, independent SMTP receipt and heartbeat, durable retry and clean shutdown. No test provider sends outside loopback, no clock mocks. Candidate pending; service-wide crash with active descendants and external process-tree supervision remain deployment gates, as do external mobile receipt and safe retention.

The fault suite also isolates its server in a new Linux process group and kills that group while a TLS attempt is in flight. It verifies the old provider is no longer executing (a zombie is acceptable after parent death), starts the same database, rejects the old session, preserves open incidents, settles the abandoned attempt as UNKNOWN, and obtains actual network receipt after retry. This is a controlled test harness, not a production process-tree supervisor; production service-manager/cgroup qualification remains open.


## REL-002 slice 1 — simultaneous VPN correlation
Migration 0008 adds CORRELATED_VPN to the existing durable outbox reason while preserving all IDs, leases, attempts and deadlines. Technical MAIN/Torrent/BOTH incidents remain independent. Only untouched same-cycle individual OPEN intents are suppressed in the same writer transaction as the aggregate OPEN. A suppressed individual recovery is also suppressed; after aggregate recovery, a still-open child is released for notification. Previously attempted messages (including ambiguous attempts) are never rewritten by this policy. No cross-gateway or DNS/Health Core suppression, no claim of root cause, and no retrospective rewrite of old history. Local CUDY notification ownership and WAN/reachability escalation remain separate REL-002 work. Existing mixed/fault E2E now use independent DNS and Health Core incidents to retain the multi-job/provider failure boundary without depending on redundant VPN alerts. New real TLS network correlation E2E tests simultaneous failures, partial recovery, prior individually delivered OPEN and independent recovery. No production changes.


## REL-004 slice 1 — persisted delivery diagnostics (candidate)

`signum delivery-status /path/to/signum.sqlite3` reads aggregate per-channel
outbox counts from the existing database through a read-only SQLite connection.
It does not acquire runtime ownership, create a database, activate an admission
epoch, start providers, expose credentials, or publish an HTTP endpoint. Output
schema 1 distinguishes pending, inflight, terminal unknown, permanent failures,
accepted, coalesced, and terminal failures associated with currently open
incidents. Counts cover retained history, not actual recipient receipt or current
worker progress. No monotonic deadline comparisons across epochs. Exit 0 means
the snapshot was read, not that delivery is healthy; unreadable/missing or
incompatible storage returns exit 1 without a raw exception.

Qualification: unit/integration cases for pending and exhausted attempts,
recovery, invalid/missing storage; NET-E2E-06 invokes the actual CLI during
the existing real TLS rejection scenario, with independent SMTP receipt.
It verifies the terminal counts, unchanged admission epoch/outbox and separate
monitoring readiness. No production changes. Candidate CI #75 passed on `6545133e6e14762ac705b4cd7660a8952a3a4d54`
(4/4 jobs, NET-E2E-06 PASS, 36 system records); merged PR #28 at
`d7ccf127ad654b49a0ced3f0470def113b03f795`. Main CI is tracked separately. This does not resolve backlog retention,
long Retry-After policy, external monitoring or physical/LIVE acceptance.


## REL-005 slice 1 — offline backup and isolated restore (candidate)

Linux/POSIX only: stop the service and all provider descendants first, then run
`signum backup-db /private/state/signum.sqlite3 /private/backups/snapshot.sqlite3`.
Both directories must be trusted; destination directory must already be owned
by the operator and mode 0700, target and associated sidecars must not exist.
The supported owner lock refuses concurrent runtime/administration. SQLite
backup API captures committed content including WAL; a private 0600 staging
file is converted to standalone DELETE journal mode, integrity and foreign
keys and schema checked, file synced, published without overwrite via hard
link, directory synced. Copy phase has a 30-second progress deadline; full
integrity check and filesystem operations are not a hard wall-clock guarantee.
Local filesystem with hard links and fsync required; Windows unsupported.

Exit 0/BACKUP_VERIFIED means the snapshot passed these checks and publication
was confirmed, not that an off-site copy exists. Exit 1: inspect the target
before retrying (a verified file may exist if final directory sync failed).
After abrupt process death, remove private staging remnants only after
confirming no backup process owns them. Keep backups private: they contain
credential digests and monitoring history. Encryption, scheduled rotation,
off-site copies and production permissions are not implemented.

Restore rehearsal: preserve the original, copy the verified snapshot to a
fresh private state directory, run `signum init-db COPY` to establish WAL,
and start the isolated test runtime without providers. Never run two instances
against the same gateway in production. Before real restore, reconcile revoked
or rotated credentials and delivery history against post-backup changes;
old notification attempts may be ambiguous. No production restore command
or overwrite of a live DB is provided.

BACKUP-E2E-01 verifies actual owner refusal during live runtime and copies
the real WAL after SIGKILL, compares committed outbox and outage identity.
BACKUP-E2E-02 starts the restored copy as a real server, rejects the old
session, preserves outage identity, and requires two fresh beats for recovery.
Exact candidate `93d4e35e01cb6f5bb4b4086c697c705d632a0165`, CI #78 SUCCESS
4/4 (38 system records, BACKUP-E2E-01/02 PASS), merged PR #29 at
`1e6ad1036368c493645bbd12ae432194504c1149`. This is not a corruption/disaster
recovery or live production acceptance; those gates remain open.


## REL-003 slice 1 — long provider rate limits (candidate)

Migration 0009 preserves existing pause records and extends the channel
pause horizon to 30 days. Explicit positive Telegram retry_after up to that
horizon is persisted as a full channel-wide delay; the individual outbox
delay remains capped at 24h, but cannot bypass the channel pause. New epoch
rebases the full original pause conservatively. Other channels and monitoring
continue independently. Existing six-attempt budget is unchanged.

A provider instruction exceeding 30 days becomes RETRY with a durable manual
hold (NULL pause deadlines); no automatic send or expiry, including after
restart. This is intentionally conservative and avoids representing temporary
rate limiting as a permanent provider failure on the first attempt. The
operator must investigate and independently verify that the restriction has
ended before release; no automatic release or direct database mutation.

Local delivery-status includes manual_hold (0/1) and recorded_pause_delay_ms
(original persisted interval, not remaining time or proof that a finite
pause is currently active). Polling/readiness indicates loop progress, not
provider availability. Actual user receipt remains a separate gate.

NET-E2E-07/08 use real loopback TLS HTTP 429 with 86401 and 2592001 seconds,
verify independent SMTP acceptance, persisted pause/hold across real process
restart, additional heartbeat and no further Telegram send while paused.
Clock-driven regression verifies no early retry and release at the finite
boundary. Exact final candidate `6fa294d86ead136c8506536c9f8242fcd2ddf31b`,
CI #89 SUCCESS 4/4 (41 system records, NET-E2E-07/08/09 PASS), merged PR #30
at `61a392390f67072168ce10cd69a20efdad7dcf78`. No claim of waiting 30 real days
or external provider behavior. No production changes.


### Explicit offline hold release

After independently verifying that the provider restriction has ended, stop
the runtime and all provider descendants, then run:

```sh
signum release-channel-hold /private/state/signum.sqlite3 telegram --confirm-provider-cleared
```

This command refuses an active owner, missing confirmation, absent hold,
finite pause, or in-flight attempt. It removes only the indefinite hold in
one transaction with a bounded per-channel audit summary (release count, last
UTC timestamp and hold epoch). No reset of attempts, outbox deadlines or
admission epoch, no provider I/O. UTC is informational, not a deadline.
A second invocation without a new hold fails. Normal retry and epoch rebasing
still apply after restart. Confirmation is an operator assertion, not automated
verification of the provider. NET-E2E-09 checks live owner refusal, absent
confirmation, unchanged persisted history and actual TLS sends after release.
No production deployment or real provider clearance asserted.


## REL-001 slice 2 — terminal failure retention under pressure (candidate)

Migration 0010 adds bounded per-gateway/category/channel counters for
compacted permanent failures and terminal UNKNOWN outbox intents. Pressure
compaction of recovered two-event episodes prefers accepted/coalesced
history; the remainder of the 16-episode batch may contain terminal failures
if there is insufficient fully delivered/coalesced history. Only recovered
episodes with every intent terminal are eligible. No active incident, current
reachability outage, queued/retry/scheduled UNKNOWN or in-flight attempt is
removed. Counter update, child/source deletion, existing episode totals and
the triggering transition are part of the same writer transaction.

`delivery-status` exposes separate compacted_permanent_failures and
compacted_terminal_unknown counts; existing counters describe retained
outbox only. These are counts of terminal intents, not a per-event audit,
recipient receipt, or counts of individual attempts. Exact episode/attempt
history is intentionally removed for compacted episodes; a verified offline
backup is the means to preserve historical detail before maintenance.
No retroactive fabrication of counts for prior prunes.

RET-E2E-03/04 preload the actual 2048-episode cap, include terminal failures
and preserved pending/scheduled UNKNOWN, admit fresh real TCP heartbeats,
verify atomic counts, no FK damage, local CLI diagnostics and restart.
Regressions cover active/queued/in-flight preservation and rollback.
Existing hard cap remains fail-closed if only pending or active history
is eligible for preservation: this slice does not authorize dropping any
pending notification or guarantee ingestion under indefinite backlog.
Explicit pressure diagnostics and a bounded unresolved-backlog policy
remain required before production. No VACUUM, disk shrink, or live changes.
Exact candidate `d45ef577acc0e5145ce238e77f8fb3b54d8cbd4c`, CI #92 SUCCESS
4/4 (43 system records, RET-E2E-03/04 PASS), merged PR #31 at
`acb821234ed42516b28786a5bbc86bd50d71ae2a`.


## REL-001 slice 3 — full pending component pressure isolation (candidate)

If a fresh confirmed component OPEN would exceed the 2048-episode cap
and compaction cannot free a slot, do not roll back an otherwise valid
heartbeat. Preserve all existing history and pending intents. Instead
increment a durable per-gateway/category deferred threshold counter in
the same receipt transaction; no new incident or notification is fabricated.
The caller clears its debounce streak as usual. Another three fresh failure
samples can retry admission. Fresh recovery without a recorded OPEN does
not fabricate a RECOVERED event. Other categories, evidence and reachability
continue normally. This deliberately sacrifices detailed tracking of new
component episodes during saturation to preserve transport liveness; it is
not lossless incident recording or eventual delivery of every deferred event.
Counters measure threshold crossings, not distinct outages. Storage errors
still roll back the receipt; only the explicit cap branch defers.

`signum pressure-status PATH` returns a local read-only JSON snapshot with
per-gateway/category retained/open/pending episode counts, capacity units
and limit, at_capacity (0/1) and cumulative deferred_thresholds. Reachability
uses source event units (4096); component categories use incident units (2048).
At capacity does not imply no compactable history, and historical deferrals
do not assert an active failure. No epoch activation, provider I/O or public
endpoint. Existing readiness indicates runtime progress, not absence of
saturated component categories.

RET-E2E-05 seeds the actual cap with all pending recovery intents, accepts
six real heartbeats, verifies two counted deferrals, independent VPN
incidents, unchanged protected outbox and CLI pressure diagnostics.
RET-E2E-06 restarts after capacity relief in an offline synthetic fixture
(one recovery marked accepted), admits a fresh component OPEN, checks
compaction and persisted counters. This relief is not a real provider send;
actual network provider settlement is covered separately in prior suites.
Regression checks atomic rollback on counter write error, missing/corrupt
database refusal and independent component progress.

Critical reachability event cap is unchanged; complete saturation of that
history can still fail closed and affect watchdog readiness. Production
requires a separate reachability overflow policy and independent alerting
on pressure, as well as operator acceptance of the deferred component
semantics. No automatic deletion of pending work, cap increase, or deployment.
Exact candidate `06ae2a3351fcbb82a200b98e6a9dc1a8edc6777d`, CI #97 SUCCESS
4/4 (45 system records, RET-E2E-05/06 PASS), merged PR #32 at
`def0b537303e7b74b6262f1f0bcfee4f7a8e7d0f`.


## REL-001 slice 4 / REL-006 — critical reachability pressure (candidate)

New detailed reachability OPEN reserves space for both source events before
admission (4096 event cap). Existing legacy OPEN occupying the last slot may
close once (at most cap+1 for that legacy episode); subsequent OPEN must again
reserve two slots. Normal terminal history compaction is unchanged.
When only protected history remains, migration 0012 permits a bounded
one-row-per-gateway current outage reserve. The watchdog still records the
actual LOST state and outage identity; two fresh beats still recover it.
The deferred OPEN has original detection epoch/time, but no detailed incident
or outbox intent until promoted. It does NOT mean a notification was sent.
No previous pending intent is dropped and no historical timestamp fabricated.

While the deferred outage remains current, try promotion at most every 30s
per epoch (immediate on epoch change and on confirmed recovery). If two
slots become available, create the original LOST source/incident/outbox with
the same identity and original observation epoch/time. On recovery, a
promoted episode follows normal settlement/coalescing. If there is still
no space at recovery, clear the active reserve and increment
unrecorded_recoveries; no fabricated notification or unbounded replay.
Durable invariant: deferred_opens = promoted_opens + unrecorded_recoveries
+ active reserve (0/1). All state/queue changes share the receipt/watchdog
transaction; DB errors still fail closed.

Local pressure-status adds deferred_outages, promoted_outages,
unrecorded_recoveries and active_deferred_outage for reachability.
GET /health/coverage is a separate aggregate, no-store diagnostic:
503 for active deferred reachability, any unrecorded recovery or historical
component deferral; 200 means no recorded history gap under this policy,
not provider receipt, transport reachability or complete monitoring evidence.
It does not gate ingestion, replace /health/ready or trigger automatic
restart. Historical gaps persist; operator reconciliation/acknowledgment
and external metamonitor delivery are still required before production.
Promotion resolves an active deferred marker, but is not proof of receipt
or that the original alert deadline was met.

RET-E2E-07/08/09 seed 4096 actual source events with protected pending
intents, wait the real 100-second watchdog, preserve the current outage
across a real restart, accept two fresh beats (duplicate does not recover),
verify persistent coverage gap when still full, then rehearse promotion in
an isolated verified snapshot with offline synthetic capacity relief.
No provider receipt is claimed from the fixture relief. Clock-driven
regression checks promotion after actual queue settlement API, 30s retry
boundary, and legacy recovery slot. No real router or VPS deployment.
Candidate CI pending.

### SNT-040A — independent coverage observation (LAB-only candidate)

The previous reachability-pressure candidate `d29c3d4ea6fe090e3e0627b3fadcb67a3452344c`
passed [CI #102, all four jobs](https://github.com/bsekinaev/SIGNUM/actions/runs/50693144439).
The new slice extends its existing pressure E2E; it does not introduce a
production monitor, scheduler or notification channel.

The LAB harness starts a separate one-shot Python process with an empty
environment. The process reads only the two aggregate, unauthenticated
loopback HTTP endpoints; it does not inspect SQLite, use credentials,
acknowledge or clear gaps, restart SIGNUM, or send messages.

| Case | Expected observation |
| --- | --- |
| META-E2E-01 | Ready 200, coverage 200: no recorded gap |
| META-E2E-02 | Ready 200, coverage 503: recorded gap, not service outage |
| META-E2E-03 | Both TCP connections refused after the harness stops the process |
| META-E2E-04 | Restart and two fresh beats: ready again; historical gap still visible |
| META-E2E-05 | Isolated snapshot promotion: no recorded gap; not delivery evidence |

Unexpected or ambiguous responses, per-socket timeouts and mixed transport
observations are UNKNOWN. The LAB harness enforces a separate 15-second
process deadline and fails the test if it is exceeded. The two HTTP reads
are sequential, not an atomic health snapshot. A successful observer exit
means only that it reported a
classification, not that SIGNUM is healthy. The fixture still verifies
the full pending-history cap, intact pending intents and original outage
identity/time. No new fault duration or redundant watchdog wait is added.

External metamonitor deployment, independent alert delivery, operator
reconciliation of historical gaps, direct-WAN reachability, VPS/Compose
isolation and owner-approved LIVE tests remain pending under #1, #8 and #9.
