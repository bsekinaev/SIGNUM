# Модель угроз SIGNUM (design)
Активы: integrity heartbeat/incident history, credentials, получатели, доступность API/watchdog/DB, приватность домашней инфраструктуры и сайта. Границы доверия: CUDY→WAN→TLS reverse proxy→API→DB→providers; отдельный внешний monitor. Public repo — только обезличенные данные.

| Угроза | Контроль и обязательная проверка |
|---|---|
| Поддельный gateway | Индивидуальный секрет, ручной registry, rate limit, rejection tests |
| Replay / delayed packet | Session expiry/fencing, challenge, sequence, no lease extension on duplicate; lost ACK/reboot/restore tests |
| MITM / DNS poisoning | TLS verification, fixed endpoint, no redirects; не отключать TLS ради bootstrap |
| Compromised VPS | No remote commands, no router SSH keys, separate bot secrets, no router control privileges |
| Route leak | Narrow router-origin path, no client bypass, IPv4/IPv6/DNS negative tests |
| Secret leakage | No auth headers/body/raw logs, redaction, private credentials, rotation/revocation, secret scan |
| DoS / schema abuse | Request body limit, rate limits before costly work, bounded concurrency/timeouts, strict allowlist fields |
| DB full / corruption | No false ACK, monitoring gap, alert external monitor, backup/restore tests |
| Clock skew / watchdog stop | Server monotonic deadlines where possible, restart gap semantics, independent progress monitor |
| Provider error / duplicate | Outbox durable leases, retry budget, per-channel isolation, no false receipt |
| Cross-gateway data leak | Scoped credentials and DB queries, isolation tests; no public registration/dashboard |
| Site resource contention | Separate resources, no privileged containers, baseline/regression/rollback |
| Supply chain | Lock dependencies, pinned action revisions/images, verify checksums, review updates |

Остаточные риски: compromised gateway может сообщать ложные данные; endpoint блокируется даже при живом WAN; VPS и сайт имеют общую failure domain; email/SMS могут быть недоступны получателю; at-least-once может дать дубликаты. Не обещать точную причину loss или guaranteed receipt. Threat model обновляется до протокола, deployment и релиза. Критические findings блокируют release.
