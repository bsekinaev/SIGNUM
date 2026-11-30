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
