"""ConversationService: orchestrate one inbound message end to end.

Channel-agnostic. Given a clinic and an incoming message it loads history from
the DB, runs the agent, persists the new messages and any bookings, and
notifies the clinic owner. The webhook (and future channels) just call
``handle``.
"""

import logging

from sqlalchemy.orm import Session

from agent.clinic_config import ClinicConfig
from agent.service import run_conversation
from db import repository
from notifications.base import Notifier
from notifications.factory import get_notifier

logger = logging.getLogger(__name__)


class ConversationService:
    """Load history, run the agent, persist results, notify the owner."""

    def __init__(self, db: Session, notifier: Notifier | None = None) -> None:
        self.db = db
        self.notifier = notifier or get_notifier()

    def handle(self, clinic: ClinicConfig, conversation_id: str | None, text: str) -> tuple[str, str]:
        """Process one message; return (conversation_id, reply_text)."""
        convo = repository.get_or_create_conversation(self.db, conversation_id, clinic.id)

        history = repository.load_history(convo)
        history.append({"role": "user", "content": text})

        result = run_conversation(history, clinic, db=self.db)

        repository.add_message(self.db, convo, "user", text)
        repository.add_message(self.db, convo, "assistant", result.reply)
        for booking in result.bookings:
            repository.add_booking(self.db, convo, clinic.id, booking)
        for cancellation in result.cancellations:
            repository.mark_booking_cancelled(self.db, cancellation["booking_id"])
        for reschedule in result.reschedules:
            repository.update_booking_time(
                self.db, reschedule["booking_id"], reschedule["start"], link=reschedule.get("link")
            )
        self.db.commit()

        # Notify AFTER commit so a notification failure can't lose the booking.
        for booking in result.bookings:
            try:
                self.notifier.notify_booking(clinic, booking)
            except Exception:  # noqa: BLE001 - notification must never break a booking
                logger.exception("Owner notification failed for clinic %s", clinic.id)
        for cancellation in result.cancellations:
            try:
                self.notifier.notify_cancellation(clinic, cancellation)
            except Exception:  # noqa: BLE001 - notification must never break a cancellation
                logger.exception("Owner cancellation notice failed for clinic %s", clinic.id)
        for reschedule in result.reschedules:
            try:
                self.notifier.notify_reschedule(clinic, reschedule)
            except Exception:  # noqa: BLE001 - notification must never break a reschedule
                logger.exception("Owner reschedule notice failed for clinic %s", clinic.id)

        return convo.id, result.reply
