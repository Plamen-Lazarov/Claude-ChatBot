"""SMTP email notifier.

Emails the clinic owner about each booking. Falls back to logging (rather than
raising) when SMTP isn't configured or the clinic has no owner email, so a
notification problem never blocks a booking.
"""

import logging
import smtplib
from email.message import EmailMessage

from agent.clinic_config import ClinicConfig
from notifications.base import Notifier
from notifications.log import LogNotifier

logger = logging.getLogger(__name__)


class EmailNotifier(Notifier):
    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        user: str = "",
        password: str = "",
        sender: str = "",
        use_tls: bool = True,
        fallback: Notifier | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._sender = sender or user
        self._use_tls = use_tls
        self._fallback = fallback or LogNotifier()

    def notify_booking(self, clinic: ClinicConfig, booking: dict) -> None:
        if not clinic.owner_email:
            logger.warning("Clinic %s has no owner_email; logging booking instead.", clinic.id)
            return self._fallback.notify_booking(clinic, booking)
        if not self._host:
            logger.warning("SMTP not configured; logging booking instead.")
            return self._fallback.notify_booking(clinic, booking)

        msg = EmailMessage()
        msg["Subject"] = f"Нова резервация — {clinic.name}"
        msg["From"] = self._sender
        msg["To"] = clinic.owner_email
        msg.set_content(self._body(clinic, booking))

        with smtplib.SMTP(self._host, self._port) as smtp:
            if self._use_tls:
                smtp.starttls()
            if self._user:
                smtp.login(self._user, self._password)
            smtp.send_message(msg)
        logger.info("Booking notification emailed to %s", clinic.owner_email)

    def notify_cancellation(self, clinic: ClinicConfig, cancellation: dict) -> None:
        if not clinic.owner_email or not self._host:
            return self._fallback.notify_cancellation(clinic, cancellation)

        msg = EmailMessage()
        msg["Subject"] = f"Анулиран час — {clinic.name}"
        msg["From"] = self._sender
        msg["To"] = clinic.owner_email
        # Non-PII only: the patient's data is erased in the same operation.
        msg.set_content(
            "Час беше анулиран чрез ClinicBot "
            "(по заявка на пациент за изтриване на данни). Часът е свободен отново:\n\n"
            f"Клиника: {clinic.name}\n"
            f"Услуга: {cancellation.get('service')}\n"
            f"Час: {cancellation.get('start')}\n"
        )

        with smtplib.SMTP(self._host, self._port) as smtp:
            if self._use_tls:
                smtp.starttls()
            if self._user:
                smtp.login(self._user, self._password)
            smtp.send_message(msg)
        logger.info("Cancellation notification emailed to %s", clinic.owner_email)

    def notify_reschedule(self, clinic: ClinicConfig, reschedule: dict) -> None:
        if not clinic.owner_email or not self._host:
            return self._fallback.notify_reschedule(clinic, reschedule)

        msg = EmailMessage()
        msg["Subject"] = f"Преместен час — {clinic.name}"
        msg["From"] = self._sender
        msg["To"] = clinic.owner_email
        msg.set_content(
            "Час беше преместен чрез ClinicBot:\n\n"
            f"Клиника: {clinic.name}\n"
            f"Име: {reschedule.get('name')}\n"
            f"Телефон: {reschedule.get('phone')}\n"
            f"Услуга: {reschedule.get('service')}\n"
            f"Стар час: {reschedule.get('old_start')}\n"
            f"Нов час: {reschedule.get('start')}\n"
        )

        with smtplib.SMTP(self._host, self._port) as smtp:
            if self._use_tls:
                smtp.starttls()
            if self._user:
                smtp.login(self._user, self._password)
            smtp.send_message(msg)
        logger.info("Reschedule notification emailed to %s", clinic.owner_email)

    @staticmethod
    def _body(clinic: ClinicConfig, booking: dict) -> str:
        return (
            "Нова резервация чрез ClinicBot:\n\n"
            f"Клиника: {clinic.name}\n"
            f"Име: {booking.get('name')}\n"
            f"Телефон: {booking.get('phone')}\n"
            f"Услуга: {booking.get('service')}\n"
            f"Час: {booking.get('start')}\n"
            f"Връзка към събитието: {booking.get('link')}\n"
        )
