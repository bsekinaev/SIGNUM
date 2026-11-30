"""Independent SMTP adapter with implicit TLS and one explicit recipient."""

import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.policy import SMTP

from signum.providers.messages import render
from signum.storage.delivery import Lease, Result

TIMEOUT_SECONDS = 5
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


@dataclass(frozen=True)
class EmailConfig:
    host: str
    port: int
    username: str = field(repr=False)
    password: str = field(repr=False)
    sender: str = field(repr=False)
    recipient: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            HOST.fullmatch(self.host) is None
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
            or not self.username
            or not self.password
            or len(self.username) > 320
            or len(self.password) > 1024
            or any(c in self.username + self.password for c in "\r\n\x00")
        ):
            raise ValueError("invalid SMTP configuration")
        for address in (self.sender, self.recipient):
            if len(address) > 254 or ADDRESS.fullmatch(address) is None:
                raise ValueError("invalid SMTP address")


def classify(code: int) -> Result:
    if 400 <= code < 500:
        return Result("RETRY")
    if 500 <= code < 600:
        return Result("PERM_FAILED")
    return Result("UNKNOWN")


class EmailProvider:
    def __init__(self, config: EmailConfig) -> None:
        self._config = config

    def deliver(self, lease: Lease) -> Result:
        if lease.channel != "email":
            return Result("PERM_FAILED")
        notification = render(lease)
        config = self._config
        message = EmailMessage(policy=SMTP)
        message["From"] = config.sender
        message["To"] = config.recipient
        message["Subject"] = notification.subject
        domain = config.sender.split("@")[1]
        message["Message-ID"] = f"<signum-{lease.episode_id}-{lease.kind.lower()}@{domain}>"
        message.set_content(notification.body)
        client: smtplib.SMTP_SSL | None = None
        data_started = False
        try:
            client = smtplib.SMTP_SSL(
                host=config.host,
                port=config.port,
                timeout=TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
            code, _ = client.ehlo()
            if code != 250:
                return classify(code)
            client.login(config.username, config.password)
            code, _ = client.mail(config.sender)
            if code != 250:
                return classify(code)
            code, _ = client.rcpt(config.recipient)
            if code not in (250, 251):
                return classify(code)
            data_started = True
            code, _ = client.data(message.as_bytes())
            return Result("ACCEPTED") if code == 250 else classify(code)
        except ssl.SSLCertVerificationError:
            return Result("PERM_FAILED")
        except smtplib.SMTPResponseException as exc:
            return classify(exc.smtp_code)
        except smtplib.SMTPNotSupportedError:
            return Result("PERM_FAILED")
        except (OSError, smtplib.SMTPException):
            return Result("UNKNOWN" if data_started else "RETRY")
        finally:
            if client is not None:
                client.close()
