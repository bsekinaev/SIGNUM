# SNT-020A — Fault qualification

All tests use temporary synthetic SQLite files. No router, VPS, real credential or production service is involved.

- SQLite allocation exhaustion: set max_page_count to current page_count and force a 1 MiB allocation in a trigger during heartbeat transaction. Expect UNAVAILABLE, no last_seen, no sequence advancement, no partial samples, retry succeeds after removal of injection. This exercises SQLITE_FULL, not real filesystem/device exhaustion.
- Process kill: a separate child holds an uncommitted SQLite writer transaction changing admission rows; parent waits for a bounded marker, kills child, reopens connections and verifies rollback, successful heartbeat and integrity_check. This is actual subprocess termination, not full service kill after commit or physical power loss.
- Backup/restore: SQLite online backup API to a separate file; simulate credential rotation after backup; restored database activates a new epoch, rejects old session, offline credential rotation reconciles old token before fresh admission. This is a synthetic recovery procedure, not an automated operational backup/restore tool.

Operational blockers: actual filesystem full and hardware failure, whole-service termination at ACK/commit boundaries, backup permission/retention and restore runbook with owner approval, external metamonitor, safe journal retention, LAB/LIVE CUDY integration. Do not interpret tests as production qualification. Exact SHA and CI results recorded in PR/Issue #4.
