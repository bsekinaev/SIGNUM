# SNT-020A — Durable admission, slice 1

Status: candidate. Internal Python adapter only; no deployed service.
SQLAlchemy Core + Alembic, local SQLite file, WAL/FULL, foreign keys, 1000 ms busy timeout. Explicit migrate(engine) under writer lock before activate. No automatic downgrade, no database creation in HTTP startup. Migration 0001 establishes gateway registry, current session and singleton epoch. The database must be on local persistent storage with restricted OS permissions; never commit actual database or tokens.

AdmissionStore.activate explicitly creates a random epoch and fences older instances and sessions. Activate once per controlled service lifetime; do not invoke on requests. Monotonic times are meaningful only in the current epoch; historical last_seen is retained internally but reads return None across epochs. Monitoring gap journal and reachability recovery are not yet implemented. Restore must be offline and reconciled with credential revocation/rotation; do not run the old process concurrently with restore.

Trusted local provision returns a random token once after commit; only digest is persisted. rotate/revoke serialize with admission and delete the current session. No public enrollment/administration endpoint. Unknown/disabled/incorrect token maps to UNAUTHORIZED. Credentials and request content are not logged; DB errors map to UNAVAILABLE. SQLite file/backup still contains sensitive session metadata.

BEGIN IMMEDIATE serializes credential/session lookup, challenge consumption, sequence/digest and last_seen update; response returned only after commit. A duplicate changes nothing. Faults roll back, including nonce consumption; challenge expiry checked again before commit. Receipt is bounded to the current session (not a heartbeat history). Sample evidence is not yet persisted, so do not expose this adapter as a working monitoring ingest endpoint. Subsequent slice must atomically incorporate sample dedup/current evidence before ACK, preserve gap/incident identity and implement independent Watchdog. HTTP rate limits, streaming body cap, error mapping, readiness, disk full and process-kill qualification remain open. No production, VPS or CUDY changes.

See [contract](../contracts/v1/semantics.md), [task #4](https://github.com/bsekinaev/SIGNUM/issues/4).


## SNT-020A slice 2 — monitoring candidate

Migration 0002 adds reachability, sample identity ledger, current component evidence and reachability event journal. Only accepted beats update monitoring and last_seen, in the same writer transaction. Watchdog ticks and ingest share the writer lock. Before accepting a fresh beat, evaluate the OLD deadline; even a delayed scan cannot erase an already elapsed outage. INIT (provision or new epoch) has explicit grace; SUSPECT after >60s, LOST at >=100s. Lost episode ID persists across restart. Two distinct accepted beats within <=60s close an episode; duplicate ACK cannot recover it. RECOVERING streak expiry returns to LOST with the same ID. Events LOST/RECOVERED are journaled; notification engine is not implemented.

New epoch resets current evidence, retains identity ledger and open outage ID, records latest previous epoch and gap count; no fabricated historical duration. On monotonic regression operations fail closed; controlled reactivation is necessary and records a gap. Watchdog runner is an internal cancellable loop (<=5s interval, exits on error), not an installed service/supervisor. Snapshot evaluates reachability and expiration, not a public API. Independent runtime readiness and metamonitor remain open.

Known samples use conservative expiry; same identity cannot extend expiry, be counted twice or reappear after supersession, boot change or epoch change. Conflicting identity gives UNKNOWN; missing/expired evidence never reports OK. LAN stays UNKNOWN until an independent evidence adapter exists. Explicit unknown/stale overwrites current evidence. A trustworthy agent must keep identities stable, rotate IDs for new context and invalidate observations on changes; actual CUDY integration remains #7.

Bounded MVP policy: 64 registered gateways, 300000 identity rows and 4096 reachability events per gateway. At identity cap, transport can continue, new component evidence is UNKNOWN and saturation flag is set; no eviction/replay loophole. At event cap transition fails closed (UNAVAILABLE), not silent deletion. No automatic pruning until safe retention and durable incident consumer design; measured storage budget, recovery/compaction policy and external saturation alert are release blockers. No real disk-full/power-loss/restore or OpenWrt LAB evidence yet.


## SNT-030A
See [Incident Engine and Outbox](INCIDENTS.md) for the next migration and current delivery limitations.
