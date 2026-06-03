"""Log-based notifier (default fallback).

Writes each booking to the application log. Always available, needs no secrets,
and serves as the fallback when email/SMS aren't configured.
"""

import logging

from agent.clinic_config import ClinicConfig
from notifications.base import Notifier

logger = logging.getLogger(__name__)


class LogNotifier(Notifier):
    def notify_booking(self, clinic: ClinicConfig, booking: dict) -> None:
        logger.info(
            "NEW BOOKING @ %s — %s, тел. %s, %s, %s (%s)",
            clinic.id,
            booking.get("name"),
            booking.get("phone"),
            booking.get("service"),
            booking.get("start"),
            booking.get("link"),
        )
