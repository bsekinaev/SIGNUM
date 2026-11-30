# Security policy
SIGNUM находится на стадии проектирования; поддерживаемых production releases пока нет.
Не размещайте уязвимости с воспроизводимыми секретами, приватными IP, VPN config, токенами или данными реального шлюза в публичных Issues. Используйте GitHub private vulnerability reporting, если включён, либо приватно свяжитесь с владельцем через профиль репозитория; не публикуйте exploit details до согласования.
Секреты только вне Git, индивидуальные credentials, TLS verification, минимальные привилегии, redacted logs. Remote commands и универсальный shell API запрещены. [Модель угроз](docs/THREAT_MODEL.md). Не тестировать чужие/production системы без разрешения.
