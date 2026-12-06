# SIGNUM — архитектура v0.1
Исходный дизайн: 30.11.2026. Актуализация: 04.12.2026. Серверное ядро реализовано; production, native transport и LIVE не приняты. [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52) — исходное ТЗ. [ADR](adr/0001-repo-boundary.md), [интеграция](INTEGRATION.md), [модель угроз](THREAT_MODEL.md), [приёмка](ACCEPTANCE.md).

## Цель и границы
Независимая детекция потери связи с домашним шлюзом и доставка аварий даже при отказе VPN/WAN. CUDY владеет локальными наблюдениями, маршрутизацией, recovery и agent; SIGNUM владеет внешней доступностью, серверным состоянием и доставкой. Никаких remote commands, входящих портов на CUDY, runtime-зависимости от VPS/GitHub. При отказе SIGNUM домашняя сеть не должна деградировать.

```mermaid
flowchart LR
  H["CUDY monitor"] --> A["Read-only agent"]
  A -->|"HTTPS direct WAN"| I["API ingest"]
  I --> D[("SQLite")]
  W["Watchdog"] --> D
  D --> O["Outbox worker"]
  O --> T["Telegram"]
  O --> E["Email"]
  M["Independent monitor"] -->|"Checks service progress"| W
  M --> E
```

## Компоненты и процессы
Модульный монолит Python 3.13, FastAPI/Pydantic, SQLAlchemy/Alembic, SQLite WAL на локальном durable volume. Один runtime владеет epoch, API и Watchdog; отдельные потоки доставки вызывают изолированные дочерние процессы провайдеров. Delivery не должна блокировать ingest/watchdog. Один writer transaction за раз; короткие транзакции, busy timeout, тесты конкуренции. Начальные зависимости фиксируются lock-файлом. Не вводим Redis/Celery/PostgreSQL до измеренной необходимости.
Сущности: gateway registry, sessions, heartbeat receipts, component samples, gateway_state, incidents, outbox, delivery attempts, maintenance, monitoring gaps, audit log. Дедупликация последнего принятого sequence/digest на сессию; unique(event,channel). Atomic state+incident+outbox commit; HTTP ACK только после durable commit. Backup через SQLite backup API, проверка restore, не копирование активного DB/WAL вручную.

## Семантика состояний
Reachability INIT/ONLINE/SUSPECT/LOST/RECOVERING; компоненты OK/DOWN/DEGRADED/UNKNOWN/STALE/DISABLED; delivery QUEUED/INFLIGHT/ACCEPTED/RETRY/PERM_FAILED/COALESCED/UNKNOWN. Оси независимы. Lost heartbeat не доказывает WAN/power/crash. Recovery связи не означает OK всех компонентов. Один cached sample не считается новым наблюдением. При отсутствии свежего evidence UNKNOWN/STALE, LAN UNKNOWN без клиентского доказательства.
Начальная политика LAB: heartbeat 30s, bounded jitter, suspect >60s, deadline 100s от последнего свежего принятого heartbeat, scan <=5s, first attempt <=115s при здоровом сервере (не получение пользователем). Два свежих heartbeat для recovery; 3 отдельных failure observations / 2 success или подтверждённый локальный lifecycle. При clock jump/server restart/downtime учитывать monitoring gap и неопределённость, не придумывать длительность. Maintenance TTL, owner audit, отсутствие бесконечного mute.

## Доставка и источники
Для потери связи и обоих VPN: Telegram и Email параллельно, не только при ошибке Telegram. SMS optional после отдельного согласования. Telegram API accepted не означает receipt/read на телефоне. Outbox lease, retry/backoff, 429 Retry-After per provider, permanent errors; at-least-once с возможным ambiguous duplicate. Согласовать ownership категорий с CUDY (локальные факты / внешняя reachability); стабильный episode ID, catch-up summary, не рассылать старый OPEN после RECOVERED. Не удалять pending для сокрытия backlog, ограничивать storage и сигнализировать saturation. 24/7 сбой+восстановление, без повторных напоминаний, сводки по запросу.

## Deployment (только после GO)
Существующий VPS — кандидат, не проверен. Отдельный Compose project, сеть/volume/secrets, nonroot, read-only rootfs где возможно, только ingress через HTTPS reverse proxy, без публичной БД/admin/metrics/docker socket/host network. Начальный бюджет API+workers 256 MiB, 0.5 vCPU, данные 512 MiB, уточнить замерами. 7d raw/30d daily/90d incidents — проектные сроки, активные/недоставленные не prune без политики. Site baseline до/после и rollback только SIGNUM. Независимый внешний monitor проверяет прогресс watchdog/DB и liveness delivery; HTTP 200 сам по себе недостаточен. Отказ VPS и SIGNUM — общая failure domain; внешний watchdog и альтернативный канал обязательны для заявленного сценария.

## Не входит в MVP
Публичный dashboard, fleet management, multi-tenant, платные SMS, remote commands, новые брокеры, публичный SaaS. Никаких изменений production до отдельного разрешения.
