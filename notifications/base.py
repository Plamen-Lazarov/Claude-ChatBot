"""Owner-notification interface.

Mirrors the Channel pattern: each way of alerting the clinic owner about a new
booking is a Notifier implementation, selected by config. The orchestration
code depends only on this interface.
"""

import logging
from abc import ABC, abstractmethod

from agent.clinic_config import ClinicConfig

logger = logging.getLogger(__name__)


class Notifier(ABC):
    """Sends the clinic owner a notification about a confirmed booking."""

    @abstractmethod
    def notify_booking(self, clinic: ClinicConfig, booking: dict) -> None:
        """Notify the owner of ``clinic`` about ``booking``.

        ``booking`` is the confirmed-booking dict produced by the agent:
        name, phone, service, start, event_id, link.
        """

    def notify_cancellation(self, clinic: ClinicConfig, cancellation: dict) -> None:
        """Notify the owner that an appointment was cancelled (e.g. a patient's
        GDPR erasure request) so they know the slot is free again.

        ``cancellation`` carries only non-PII fields (``service``, ``start``) —
        the patient's name/phone are erased in the same operation. Defaults to a
        log line; channels may override (e.g. email). Never raises.
        """
        logger.info(
            "CANCELLED booking @ %s — %s, %s (slot freed)",
            clinic.id,
            cancellation.get("service"),
            cancellation.get("start"),
        )
