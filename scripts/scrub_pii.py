"""GDPR data-retention scrub.

Anonymizes personal data (patient name, phone, and the conversation's message
contents) for appointments older than RETENTION_DAYS. Non-PII fields (service,
time, calendar ids) are kept for analytics. Idempotent.

Run manually or via Windows Task Scheduler / cron:
    python -m scripts.scrub_pii            # apply
    python -m scripts.scrub_pii --dry-run  # report only, no changes
"""

import argparse
from datetime import datetime, timedelta, timezone

from config.settings import configure_logging, get_settings
from db.models import Booking, Message
from db.repository import REDACTED as _REDACTED
from db.session import SessionLocal


def _parse(value: str) -> datetime | None:
    """Parse a stored ISO start_time; treat naive timestamps as UTC."""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def scrub(db, *, now: datetime | None = None, retention_days: int | None = None, dry_run: bool = False) -> dict:
    """Redact PII for appointments older than the retention window.

    Returns counts of redacted bookings and messages.
    """
    now = now or datetime.now(timezone.utc)
    if retention_days is None:
        retention_days = get_settings().retention_days
    window = timedelta(days=retention_days)

    bookings_scrubbed = 0
    messages_scrubbed = 0
    for booking in db.query(Booking).all():
        appt = _parse(booking.start_time)
        if appt is None or appt + window >= now:
            continue
        if booking.patient_name != _REDACTED:
            booking.patient_name = _REDACTED
            booking.phone = _REDACTED
            bookings_scrubbed += 1
        for msg in db.query(Message).filter(Message.conversation_id == booking.conversation_id):
            if msg.content != _REDACTED:
                msg.content = _REDACTED
                messages_scrubbed += 1

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return {"bookings_scrubbed": bookings_scrubbed, "messages_scrubbed": messages_scrubbed}


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Scrub PII from old bookings/messages.")
    parser.add_argument("--dry-run", action="store_true", help="report only, make no changes")
    args = parser.parse_args()
    with SessionLocal() as db:
        result = scrub(db, dry_run=args.dry_run)
    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    print(
        f"[{mode}] retention={get_settings().retention_days}d "
        f"bookings_scrubbed={result['bookings_scrubbed']} "
        f"messages_scrubbed={result['messages_scrubbed']}"
    )


if __name__ == "__main__":
    main()
