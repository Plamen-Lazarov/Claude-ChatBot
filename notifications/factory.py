"""Select the configured Notifier implementation from settings."""

import logging

from config.settings import get_settings
from notifications.base import Notifier
from notifications.email import EmailNotifier
from notifications.log import LogNotifier

logger = logging.getLogger(__name__)


def get_notifier() -> Notifier:
    """Build the Notifier chosen by NOTIFICATION_CHANNEL (defaults to log)."""
    settings = get_settings()
    channel = (settings.notification_channel or "log").lower()
    if channel == "email":
        return EmailNotifier(
            host=settings.smtp_host,
            port=settings.smtp_port,
            user=settings.smtp_user,
            password=settings.smtp_password,
            sender=settings.smtp_from,
            use_tls=settings.smtp_use_tls,
        )
    if channel not in ("log", "none", ""):
        logger.warning("Unknown NOTIFICATION_CHANNEL %r; using log.", channel)
    return LogNotifier()
