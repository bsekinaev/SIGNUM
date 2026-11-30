# ADR-0002 — Минимальный серверный стек
Статус: Proposed, подтвердить SNT-001 / preflight.
Решение: Python 3.13, FastAPI, Pydantic Settings, SQLAlchemy/Alembic, SQLite local WAL, HTTPX, uv lock, pytest/Ruff/mypy, Docker Compose. Отдельные bounded API/watchdog/delivery процессы, transaction outbox. No external I/O by default.
Причины: малая нагрузка одного/нескольких шлюзов, простой backup, нет Redis/Celery/PostgreSQL до измеренной необходимости. Риски: single writer, disk limits, WAL checkpoint, crash recovery; тестировать DB busy/full и restore, не использовать SQLite по NFS. Точные версии и resource budgets не утверждены; фиксировать lock после scaffold.
