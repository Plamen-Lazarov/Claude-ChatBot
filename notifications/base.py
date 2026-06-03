"""Owner-notification interface.

Mirrors the Channel pattern: each way of alerting the clinic owner about a new
booking is a Notifier implementation, selected by config. The orchestration
code depends only on this interface.
"""

from abc import ABC, abstractmethod

from agent.clinic_config import ClinicConfig


class Notifier(ABC):
    """Sends the clinic owner a notification about a confirmed booking."""

    @abstractmethod
    def notify_booking(self, clinic: ClinicConfig, booking: dict) -> None:
        """Notify the owner of ``clinic`` about ``booking``.

        ``booking`` is the confirmed-booking dict produced by the agent:
        name, phone, service, start, event_id, link.
        """
