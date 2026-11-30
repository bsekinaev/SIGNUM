# SNT-001 — локальная разработка

Статус: scaffold, не production. Python 3.13, uv 0.10.0. Distribution: signum-monitoring; import/CLI: signum.

Установка из зафиксированного uv.lock:

```sh
uv sync --locked --all-groups
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -q --cov=signum --cov-report=term-missing
uv run --locked signum check-config
uv run --locked signum serve
```

При согласованном изменении зависимостей выполните uv lock --python 3.13, проверьте diff и закоммитьте uv.lock. CI отклоняет отсутствующий или устаревший lock. CI на Linux/Windows проверяет точный candidate SHA. Первоначальный lock разрешён реальным uv 0.10.0 в Linux CI run #1, а не составлен вручную.

Локальный API слушает только 127.0.0.1:8000.
- GET /health/live: 200, scope=api_process; только живость API.
- GET /health/ready: 503, monitoring_not_implemented; SQLite/worker/monitoring не реализованы.
- /docs и /openapi.json доступны в development/test; в production выключены.
- SIGNUM_ENVIRONMENT: development (default), test, production. Некорректное значение отклоняется. Автоматического чтения .env нет; секреты не нужны.

PowerShell smoke в отдельном терминале при запущенном локальном API:
```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

Ожидается 200 и 503 соответственно. Нет heartbeat API, БД, доставки, исходящих сетевых вызовов приложения или deployment. Не открывать этот scaffold в интернет. SNT-010A — отдельный следующий этап.

## Local ingestion qualification (SNT-020A)

Only loopback development/test, no public endpoint or production deployment. Stop all SIGNUM instances before maintenance. Create a restricted local state directory; never use a real gateway or publish the provisioning output. Example PowerShell:

```powershell
New-Item -ItemType Directory -Force state | Out-Null
uv run --locked signum init-db state/signum.sqlite3
uv run --locked signum provision state/signum.sqlite3 gw_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
$env:SIGNUM_ENABLE_LOCAL_INGEST = "true"
$env:SIGNUM_DATABASE_PATH = "state/signum.sqlite3"
uv run --locked signum serve
```

Provision returns a synthetic lab credential once; keep it private. Startup requires an existing migrated WAL database, activates one epoch and starts a supervised local watchdog task. No migration on HTTP requests. /health/ready 200 only for local ingestion when a recent committed watchdog tick and current epoch check succeed; not delivery or production readiness. /health/live remains process-only. Ingest default off and rejected in production configuration. HTTP requests bounded to 8192 bytes, 5s body timeout, global 4 active / 8 per second / burst 16, no unbounded per-IP maps, no redirects, fixed response codes. These are provisional LAB limits; TLS reverse proxy, distributed/per-gateway fairness, actual shutdown/crash/restore qualification and external metamonitor remain pending. CLI binds loopback only, do not expose via proxy. Stop service before provisioning (activation fences prior sessions). The old scaffold section above describes default ingest-disabled mode.
