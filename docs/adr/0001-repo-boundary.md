# ADR-0001 — Отдельный репозиторий и границы ответственности
Статус: Accepted (название и отдельный repo подтверждены владельцем). 30.11.2026.
Контекст: CUDY control/data plane работает независимо от внешней платформы. Прежнее предложение monorepo заменено двумя repo.
Решение: SIGNUM — server, CUDY — native agent/health/routing/recovery. Canonical protocol in SIGNUM; immutable vendored fixtures + SHA256 in CUDY, offline tests. No Git submodules, runtime GitHub dependency or shared deployment credentials. Независимые release cycles. Связь через [HG-105](https://github.com/bsekinaev/cudy-home-gateway/issues/52).
Альтернативы: monorepo упрощает atomic changes, но связывает разные runtimes/releases; отдельный contract repo создаёт лишнюю координацию на MVP. Выбраны два repo.
Последствия: CI compatibility matrix и staged rollout обязательны; несовместимые изменения требуют нового protocol major. Локальная сеть работает без SIGNUM.
