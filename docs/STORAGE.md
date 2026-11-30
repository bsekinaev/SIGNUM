# SNT-020A — Durable admission, slice 1

Status: candidate. Internal Python adapter only; no deployed service.
SQLAlchemy Core + Alembic, local SQLite file, WAL/FULL, foreign keys, 1000 ms busy timeout. Explicit migrate(engine) under writer lock before activate. No automatic downgrade, no database creation in HTTP startup. Migration 0001 establishes gateway registry, current session and singleton epoch. The database must be on local persistent storage with restricted OS permissions; never commit actual database or tokens.

AdmissionStore.activate explicitly creates a random epoch and fences older instances and sessions. Activate once per controlled service lifetime; do not invoke on requests. Monotonic times are meaningful only in the current epoch; historical last_seen is retained internally but reads return None across epochs. Monitoring gap journal and reachability recovery are not yet implemented. Restore must be offline and reconciled with credential revocation/rotation; do not run the old process concurrently with restore.

Trusted local provision returns a random token once after commit; only digest is persisted. rotate/revoke serialize with admission and delete the current session. No public enrollment/administration endpoint. Unknown/disabled/incorrect token maps to UNAUTHORIZED. Credentials and request content are not logged; DB errors map to UNAVAILABLE. SQLite file/backup still contains sensitive session metadata.

BEGIN IMMEDIATE serializes credential/session lookup, challenge consumption, sequence/digest and last_seen update; response returned only after commit. A duplicate changes nothing. Faults roll back, including nonce consumption; challenge expiry checked again before commit. Receipt is bounded to the current session (not a heartbeat history). Sample evidence is not yet persisted, so do not expose this adapter as a working monitoring ingest endpoint. Subsequent slice must atomically incorporate sample dedup/current evidence before ACK, preserve gap/incident identity and implement independent Watchdog. HTTP rate limits, streaming body cap, error mapping, readiness, disk full and process-kill qualification remain open. No production, VPS or CUDY changes.

See [contract](../contracts/v1/semantics.md), [task #4](https://github.com/bsekinaev/SIGNUM/issues/4).
