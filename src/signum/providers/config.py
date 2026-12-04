"""Explicit local provider configuration; no network activity during loading."""

from signum.providers.secrets import load_email, load_telegram
from signum.providers.smtp import EmailProvider
from signum.providers.telegram import TelegramProvider
from signum.settings import Settings
from signum.storage.delivery import Channel
from signum.storage.worker import Provider


def configured_providers(settings: Settings) -> dict[Channel, Provider]:
    providers: dict[Channel, Provider] = {}
    if settings.telegram_secret_file is not None:
        providers["telegram"] = TelegramProvider(load_telegram(settings.telegram_secret_file))
    if settings.email_secret_file is not None:
        providers["email"] = EmailProvider(load_email(settings.email_secret_file))
    return providers
