<p align="center">
  <img src="docs/assets/signum-logo.svg" alt="SIGNUM — Every signal matters" width="480">
</p>

<h3 align="center">Independent Infrastructure Monitoring</h3>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-61DFB6?style=flat-square" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/status-design-91A8B8?style=flat-square" alt="Development status: design">
  <img src="https://img.shields.io/badge/deployment-self--hosted-101923?style=flat-square" alt="Self-hosted architecture">
</p>

**SIGNUM** — проект независимого self-hosted мониторинга инфраструктуры. Его задача — обнаруживать потерю связи с устройствами и уведомлять владельца, даже когда наблюдаемое оборудование больше не может отправлять сообщения самостоятельно.

Первый интеграционный сценарий — [CUDY Home Gateway](https://github.com/bsekinaev/cudy-home-gateway) на OpenWrt. В дальнейшем архитектура предусматривает подключение серверов, сетевых устройств и других сервисов.

> Статус: pre-alpha. Минимальный FastAPI scaffold и CI реализованы; heartbeat-протокол находится в разработке. Рабочие ingest API, агент, мониторинг и эксплуатационные гарантии ещё не реализованы.

## Зачем нужен SIGNUM

Когда домашний роутер теряет VPN, интернет или питание, локальный бот может потерять возможность отправлять уведомления. Локальная очередь доставит события после восстановления, но не предупредит о текущей аварии.

SIGNUM планируется как внешний наблюдатель: устройство периодически передаёт heartbeat, а независимый сервер обнаруживает пропуски и формирует тревогу. Если связь с устройством потеряна, система не угадывает причину — она сообщает об отсутствии наблюдения.

## Целевая архитектура

```mermaid
flowchart TD
    A["CUDY Home Gateway / OpenWrt"] -->|"Read-only health snapshot"| B["Signum Agent"]
    B -->|"HTTPS heartbeat, direct WAN"| C["SIGNUM API"]
    C --> D[("SQLite: state, incidents, outbox")]
    W["Watchdog"] --> D
    D --> N["Delivery worker"]
    N --> T["Telegram"]
    N --> E["Email"]
    M["Independent external monitor"] -->|"Monitors SIGNUM"| C
    M -->|"Independent alert"| E
```

Сервер не управляет маршрутизацией или VPN. Агент не является обязательной зависимостью локального шлюза. Прямой путь heartbeat и независимое получение уведомлений требуют отдельной проверки на реальной сети.

## Планируемые возможности

| Возможность | Назначение |
| --- | --- |
| Heartbeat monitoring | Обнаружение потери связи с устройством |
| Health observations | Различение актуальных, устаревших и неизвестных результатов |
| Incident lifecycle | Сбой, восстановление, история событий |
| Transactional outbox | Надёжная очередь доставки с повторными попытками |
| Multi-channel alerting | Telegram и независимый Email; SMS — опционально |
| Self-monitoring | Внешний контроль самого SIGNUM |
| Versioned API | Совместимость агентов и сервера без синхронных релизов |

## Предлагаемый стек

Python 3.13, FastAPI, Pydantic, SQLAlchemy, Alembic, SQLite, HTTPX, pytest, Ruff, mypy, uv, Docker Compose и GitHub Actions. Стек и ограничения ресурсов будут уточнены на этапе прототипа.

## Интеграция с CUDY

- [CUDY Home Gateway — исходный проект](https://github.com/bsekinaev/cudy-home-gateway).
- [HG-105 — требования, аудит и план интеграции](https://github.com/bsekinaev/cudy-home-gateway/issues/52).

SIGNUM отвечает за серверный API, внешний watchdog и доставку уведомлений. CUDY сохраняет собственные Health Core, Incident Engine, VPN recovery и native OpenWrt agent. Репозитории будут связаны версионируемым контрактом и тестовыми fixtures, а не runtime-зависимостью или Git submodule.

## Документация и разработка

| Раздел | Документ |
| --- | --- |
| Архитектура | [ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Контракт CUDY | [INTEGRATION.md](docs/INTEGRATION.md) |
| Безопасность | [THREAT_MODEL.md](docs/THREAT_MODEL.md), [SECURITY.md](SECURITY.md) |
| План и задачи | [ROADMAP.md](docs/ROADMAP.md), [Issues](https://github.com/bsekinaev/SIGNUM/issues) |
| Приёмка | [ACCEPTANCE.md](docs/ACCEPTANCE.md) |
| Аудит инфраструктуры | [PREFLIGHT.md](docs/PREFLIGHT.md) |
| Архитектурные решения | [ADR](docs/adr/) |
| Участие | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Локальная разработка | [DEVELOPMENT.md](docs/DEVELOPMENT.md) |

Каркас [SNT-001](https://github.com/bsekinaev/SIGNUM/issues/2) принят. Текущий этап: [SNT-010A — протокол heartbeat](https://github.com/bsekinaev/SIGNUM/issues/3), [контракт v1](contracts/v1/semantics.md). [SNT-000A — read-only preflight](https://github.com/bsekinaev/SIGNUM/issues/1) выполняется отдельно, без изменений production.

## Roadmap

- [x] Название, репозиторий и MIT License.
- [x] Концепция архитектуры и исходное ТЗ интеграции.
- [x] Стартовая инженерная документация и backlog.
- [x] Каркас Python-приложения и CI.
- [ ] Версионируемый протокол и модель сессий.
- [ ] Heartbeat API, SQLite и Watchdog.
- [ ] Incident Engine и Transactional Outbox.
- [ ] Telegram / Email и независимый мониторинг.
- [ ] Интеграция с агентом CUDY.
- [ ] Испытания на изолированном стенде и эксплуатационная приёмка.

## Безопасность и ограничения

- Только исходящие аутентифицированные HTTPS-запросы агента.
- Никаких удалённых shell-команд или управления роутером через API.
- Секреты, VPN-профили и приватная сетевая конфигурация не публикуются.
- Отсутствие heartbeat не доказывает конкретную причину отказа.
- Подтверждение отправки провайдером не равно получению уведомления пользователем.
- Развёртывание на рабочей инфраструктуре требует отдельной приёмки.

## Лицензия

[MIT License](LICENSE).

---

<p align="center"><strong>Every signal matters.</strong></p>
