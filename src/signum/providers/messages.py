"""Minimal fixed-format notifications; do not include configuration or secrets."""

import re
from dataclasses import dataclass

from signum.storage.delivery import Lease

LABELS = {
    "REACHABILITY_LOST": "Потеря связи со шлюзом",
    "WAN_DOWN": "Отказ WAN",
    "MAIN_VPN_DOWN": "Отказ MAIN VPN",
    "TORRENT_VPN_DOWN": "Отказ Torrent VPN",
    "BOTH_VPN_DOWN": "Оба VPN недоступны при подтверждённом WAN",
    "DNS_DOWN": "Отказ DNS",
    "HEALTH_CORE_DOWN": "Отказ Health Core",
}


@dataclass(frozen=True)
class Notification:
    subject: str
    body: str


def render(lease: Lease) -> Notification:
    if (
        lease.category not in LABELS
        or lease.kind not in ("OPEN", "RECOVERED")
        or not re.fullmatch(r"gw_[0-9a-f]{32}", lease.gateway_id)
        or not re.fullmatch(r"[0-9a-f]{32}", lease.episode_id)
    ):
        raise ValueError("invalid notification metadata")
    label = LABELS[lease.category]
    state = "Авария" if lease.kind == "OPEN" else "Эпизод завершён"
    note = (
        "Причина потери связи не установлена."
        if lease.category == "REACHABILITY_LOST"
        else "Состояние по подтверждённым наблюдениям, не диагностика первопричины."
    )
    if lease.kind == "RECOVERED":
        note += " Первоначальное уведомление могло не быть доставлено."
    return Notification(
        subject=f"SIGNUM: {state} — {label}",
        body=(
            f"SIGNUM | {state}\n{label}\n"
            f"Шлюз: {lease.gateway_id}\nЭпизод: {lease.episode_id}\n{note}"
        ),
    )
