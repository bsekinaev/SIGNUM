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
