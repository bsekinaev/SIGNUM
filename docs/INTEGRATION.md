# Интеграция SIGNUM ↔ CUDY
Статус: первый slice контракта v1 и эталонной модели допуска; агент и ingest API не реализованы. См. [семантику v1](../contracts/v1/semantics.md) и [ADR-0004](adr/0004-heartbeat-admission.md). [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52).

## Аудированная точка
CUDY main 01ea79c521142f569f3badfa31e377b4154c52fb, [PR #40](https://github.com/bsekinaev/cudy-home-gateway/pull/40) head 974a7639a056f183eee10731e7009c235403046b. CI #445 18/18 jobs PASS; main #444 16/17 из-за download timeout BusyBox до тестов (см. [#45](https://github.com/bsekinaev/cudy-home-gateway/issues/45)). Это baseline аудита 30.11.2026, не утверждение о текущем runtime или последующем HEAD.
Переиспользовать health.sh (observation.boot_id/incarnation/sequence/context, sample.id/checked_uptime/expires_uptime/source/valid), incidents.uc (dedup и freshness), network.sh (WAN device probes), migration-guarded procd и HGDEPLOY2. Не копировать raw context hash, raw reasons, IP, node IDs, secrets. Не запускать full health collector на каждый heartbeat.

## Направление контракта v1
Canonical schema + valid/invalid fixtures в SIGNUM contracts/v1, CUDY vendors immutable revision + SHA256; offline tests обеих сторон. Версия протокола независима от версий продуктов. API POST /api/v1/session, POST /api/v1/challenge, POST /api/v1/heartbeat; GET /health/live, GET /health/ready. Предлагаемый JSON heartbeat: schema_version, opaque gateway_id, session_id, monotonic sequence, gateway_version, uptime_seconds, observations с status/age/sample identity. Не отправлять конфигурацию и raw health. Полная схема и admission алгоритм — SNT-010A, не обещание существующего API.
TLS verify, per-gateway high-entropy credential, strict schema <=8 KiB, no redirects, server receive time authoritative. Replay old sessions/seq не продлевает lease; exact duplicate ACK без обновления last_seen; conflicting payload rejected. Ограничить задержанный ранее невиденный heartbeat через short-lived server challenge и session fencing; проработать lost ACK/clock skew/restore/token rotation в ADR. No command responses, no remote enrollment. Credentials not URL/argv/log.

## Агент
Отдельный opt-in bounded procd worker, admission/quiesce/rollback в HGDEPLOY2. Atomic sanitized read-only snapshot текущего monitor cycle; invalid snapshot не останавливает heartbeat, но даёт UNKNOWN/STALE. No parallel collector, no backlog replay; one in-flight, 5s timeout, максимум один bounded retry в пределах цикла. Freshness sample отдельно от heartbeat seq.
Direct WAN: binding curl --interface недостаточен как доказательство; проверить nft/policy routing, DNS/TLS/time bootstrap, IPv4/IPv6, endpoint без MAIN/Torrent, protected clients. No global bypass. Сначала VM/LAB. Не менять UCI/firewall/production без разрешения.
При недоступности сервера агент не влияет на локальный мониторинг/маршрутизацию, ограничивает retries.

## Совместимость и релизы
Сначала protocol design + fixtures; затем CUDY producer / SIGNUM consumer contract tests. Unknown protocol rejected explicitly; в v1 только доказанно совместимые изменения. Нет Git submodules, shared deployment credentials или runtime fetch из GitHub. Сервер immutable image; агент через CUDY HGDEPLOY2. [ADR-0001](adr/0001-repo-boundary.md). Acceptance [здесь](ACCEPTANCE.md).
