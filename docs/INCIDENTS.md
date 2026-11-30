# SNT-030A — Incident Engine / Outbox, slice 1

Scope: external reachability only. Migration 0003 creates incidents, incident_events and notification_outbox. A reachability LOST or RECOVERED event creates a corresponding incident transition and two independent delivery intents (Telegram and Email) inside the existing SQLite writer transaction. No network I/O. If any insert fails, heartbeat/Watchdog state and journal roll back together. No ACK before commit. Unique episode/event/channel keys and the existing reachability lock prevent duplicate state transitions.

Recovery coalesces still-QUEUED OPEN intents, retains history and queues a RECOVERED intent per channel. A worker must render this as an episode summary (not assume a prior OPEN was delivered). Migration 0002 → 0003 reconstructs historical episodes: closed episodes coalesced, active enabled episodes queued; disabled gateways coalesced. Revocation suppresses queued intents without fabricating recovery. Epoch changes preserve incident identity; monotonic values from different epochs must not be subtracted. No actual provider delivery is implemented, and QUEUED is not SENT.

Scope limitations: component streaks (three distinct failure samples/two successes), both-VPN correlation, notification ownership, worker leases/fencing, retry and ambiguous acceptance, attempts, provider adapters, safe retention/consumption and external readiness remain to be implemented. Current outbox only allows QUEUED/COALESCED, never claims delivery. Reachability journal cap bounds these records (max two intents per source event); saturation fails closed. No automatic deletion; storage sizing and retention are release blockers.

Local database migration must be explicit and offline. Production deployment prohibited until qualification. Tests use synthetic data. See #5 and docs/FAULT_QUALIFICATION.md.


## Slice 2 — component incidents

Migration 0004 adds bounded streak and source-watermark tables (one row per gateway/category or component). Individual categories WAN_DOWN, MAIN_VPN_DOWN, TORRENT_VPN_DOWN, DNS_DOWN, HEALTH_CORE_DOWN are reported probe states, not root-cause assertions. Three distinct newly persisted fresh DOWN samples open; two distinct fresh OK samples recover. DEGRADED, DISABLED, UNKNOWN, STALE and out-of-order samples reset streaks but do not recover incidents. Repeated IDs never advance streaks; a source watermark uses uptime minus age, strictly increasing within the same boot. A new epoch, changed boot or reachability gap resets streaks, not open incidents. Streaks expire at the earlier of evidence expiry or 60s. Distinct source identity and context correctness still rely on a trustworthy agent.

BOTH_VPN_DOWN requires fresh WAN OK and explicit known MAIN/Torrent observations; both VPN samples must be newly recorded and ordered in the same heartbeat to advance a streak. Both DOWN three times opens; at least one OK with both known twice recovers (not proof both VPNs healthy). WAN unknown/down is not recovery. No LAN incident until independent evidence. Individual probe incidents are separate from aggregate; notification ownership/correlation/dedup across categories remains a release gate.

Provisional routing: reachability, WAN and BOTH_VPN_DOWN queue Telegram + Email; other individual probe incidents queue Telegram only. No provider I/O yet. A maximum 2048 component episodes per gateway/category fails closed when saturated; no unsafe pruning. Actual delivery policy and storage budget require qualification. All changes occur inside the existing writer transaction. Migration does not infer incidents from historical sample rows.


## Slice 3
See [Delivery queue](DELIVERY.md) for persistent leases and attempts. No real providers are connected.
