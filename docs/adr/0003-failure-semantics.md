# ADR-0003 — Независимая доступность и доставка
Статус: Proposed, подтвердить protocol/acceptance.
Решение: direct WAN heartbeat opt-in, independent server deadline, separate reachability/component/delivery state. Missing heartbeat => LOST/unknown cause, not WAN_DOWN. Critical Telegram + Email parallel; provider accepted not user receipt. External monitor of SIGNUM mandatory for claimed coverage. At-least-once, no exactly-once promise.
Альтернативы: local queue only (late), second VPN (shared WAN), LTE/SMS (cost/coverage), hosted dead-man monitor only (less control). Выбран гибрид own service + independent watchdog. Независимый канал и маршрут доказать LIVE; иначе BLOCKED.
