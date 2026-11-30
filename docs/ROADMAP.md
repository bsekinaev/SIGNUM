# SIGNUM roadmap
Статус 30.11.2026: design/pre-alpha. Эпики SNT-000–060 сохраняют исходный смысл из [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52); дочерние IDs уникальны. Все задачи открыты.

| Эпик | Issue | Результат / зависимости |
|---|---|---|
| SNT-000 | [#1 SNT-000A](https://github.com/bsekinaev/SIGNUM/issues/1) | Read-only VPS/WAN/receiver preflight; параллельно scaffold |
| SNT-000 | [#2 SNT-001](https://github.com/bsekinaev/SIGNUM/issues/2) | Python scaffold, CI, local smoke |
| SNT-010 | [#3 SNT-010A](https://github.com/bsekinaev/SIGNUM/issues/3) | Protocol, auth, replay, fixtures; #2 |
| SNT-020 | [#4 SNT-020A](https://github.com/bsekinaev/SIGNUM/issues/4) | DB, ingest, watchdog; #3 |
| SNT-030 | [#5 SNT-030A](https://github.com/bsekinaev/SIGNUM/issues/5) | Incidents/outbox; #4 |
| SNT-030 | [#6 SNT-030B](https://github.com/bsekinaev/SIGNUM/issues/6) | Telegram/email; #5,#1 |
| SNT-010 | [#7 SNT-010B](https://github.com/bsekinaev/SIGNUM/issues/7) | CUDY agent + HGDEPLOY2; #3, integration #4 |
| SNT-040 | [#8 SNT-040A](https://github.com/bsekinaev/SIGNUM/issues/8) | Deployment/metamonitor; #1,#6 |
| SNT-050 | [#9 SNT-050A](https://github.com/bsekinaev/SIGNUM/issues/9) | LAB/LIVE acceptance; #7,#8 |
| SNT-060 | [#10 SNT-060A](https://github.com/bsekinaev/SIGNUM/issues/10) | Later product evolution, not MVP |

## MVP 0.1 scope
One gateway in actual acceptance, multi-gateway-safe registry data model, heartbeat, external reachability, fresh health, incidents/outbox, Telegram + independent email, metamonitor, safe deployment. No public dashboard, remote commands, paid SMS or infrastructure expansion.
## Release gate
See [ACCEPTANCE](ACCEPTANCE.md); no release tags before evidence and owner GO. SNT-001 can start without VPS changes; external preflight parallel. Future versions are proposals only.
