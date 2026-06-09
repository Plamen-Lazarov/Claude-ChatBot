"""Data-access helpers.

All ORM queries live here so the rest of the app talks to plain functions and
the ``ClinicConfig`` shape the agent already understands.
"""

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agent.clinic_config import ClinicConfig
from db.models import Booking, Clinic, Conversation, Message, SlotReservation

# How long a slot stays held while a booking is being created.
RESERVATION_TTL_MIN = 5

# Placeholder written into personal-data fields when they are erased, both by
# the on-demand GDPR request (``forget_conversation``) and the scheduled
# retention scrub (``scripts.scrub_pii``). Kept here as the single source of truth.
REDACTED = "[redacted]"


def clinic_to_config(clinic: Clinic) -> ClinicConfig:
    """Map a Clinic row to the ClinicConfig the agent/calendar code expects."""
    return ClinicConfig(
        id=clinic.id,
        name=clinic.name,
        timezone=clinic.timezone,
        # JSON keys come back as strings; restore int weekday keys + tuples.
        working_hours={int(k): tuple(v) for k, v in (clinic.working_hours or {}).items()},
        appointment_length_min=clinic.appointment_length_min,
        buffer_min=clinic.buffer_min,
        services=list(clinic.services or []),
        google_calendar_id=clinic.google_calendar_id,
        phone=clinic.phone,
        owner_email=clinic.owner_email,
        owner_phone=clinic.owner_phone,
    )


def get_clinic_config(db: Session, clinic_id: str) -> ClinicConfig | None:
    """Return the clinic's config, or None if the clinic is unknown."""
    clinic = db.get(Clinic, clinic_id)
    return clinic_to_config(clinic) if clinic else None


def get_or_create_conversation(db: Session, conversation_id: str | None, clinic_id: str) -> Conversation:
    """Fetch an existing conversation or create a new one (flushed for its PK)."""
    if conversation_id:
        existing = db.get(Conversation, conversation_id)
        if existing is not None:
            return existing
    convo = Conversation(id=conversation_id or uuid.uuid4().hex, clinic_id=clinic_id)
    db.add(convo)
    db.flush()
    return convo


def load_history(conversation: Conversation) -> list[dict]:
    """Return the conversation's messages as agent-ready role/content dicts."""
    return [{"role": m.role, "content": m.content} for m in conversation.messages]


def add_message(db: Session, conversation: Conversation, role: str, content: str) -> None:
    """Append a message to the conversation."""
    db.add(Message(conversation_id=conversation.id, role=role, content=content))


def add_booking(db: Session, conversation: Conversation, clinic_id: str, booking: dict) -> None:
    """Persist a confirmed booking produced by the agent."""
    db.add(
        Booking(
            conversation_id=conversation.id,
            clinic_id=clinic_id,
            patient_name=booking.get("name", ""),
            phone=booking.get("phone", ""),
            service=booking.get("service", ""),
            start_time=booking.get("start", ""),
            calendar_event_id=booking.get("event_id"),
            calendar_link=booking.get("link"),
            status=booking.get("status", "confirmed"),
            consent_given=bool(booking.get("consent_confirmed")),
        )
    )


def find_active_bookings(
    db: Session, clinic_id: str, phone: str, now: datetime | None = None
) -> list[Booking]:
    """Return the clinic's upcoming, confirmed bookings for a phone number.

    Used by the patient-facing cancel/reschedule flow to locate the caller's
    appointment. Past and already-cancelled bookings are excluded; results are
    sorted soonest-first. Phone is matched exactly (as stored at booking time).
    """
    now = now or datetime.now(timezone.utc)
    rows = (
        db.query(Booking)
        .filter(
            Booking.clinic_id == clinic_id,
            Booking.phone == phone,
            Booking.status == "confirmed",
        )
        .all()
    )
    upcoming = [row for row in rows if (start := _parse_iso(row.start_time)) and start >= now]
    upcoming.sort(key=lambda b: b.start_time)
    return upcoming


def mark_booking_cancelled(db: Session, booking_id: int) -> None:
    """Mark a booking cancelled. The caller commits."""
    booking = db.get(Booking, booking_id)
    if booking is not None:
        booking.status = "cancelled"


def update_booking_time(
    db: Session, booking_id: int, new_start: str, link: str | None = None
) -> None:
    """Move a booking to ``new_start`` (ISO 8601). The caller commits.

    Used by the reschedule flow to keep the DB row in step with the calendar
    event after it has been moved. Refreshes ``calendar_link`` when given.
    """
    booking = db.get(Booking, booking_id)
    if booking is not None:
        booking.start_time = new_start
        if link is not None:
            booking.calendar_link = link


def forget_conversation(db: Session, conversation_id: str) -> dict | None:
    """Erase a patient's personal data for one conversation (GDPR right to erasure).

    Redacts every message's content and the name/phone on the conversation's
    bookings, and marks those bookings ``cancelled``. Returns a summary whose
    ``cancelled`` list describes each appointment cancelled this call (non-PII
    ``service``/``start`` plus the ``event_id`` to remove from the calendar), so
    the caller can delete the calendar event and notify the owner. Returns
    ``None`` if the conversation does not exist.

    Idempotent: re-running redacts nothing further and returns an empty
    ``cancelled`` list, so a patient can safely click "delete my data" twice.
    """
    convo = db.get(Conversation, conversation_id)
    if convo is None:
        return None

    messages_redacted = 0
    for msg in convo.messages:
        if msg.content != REDACTED:
            msg.content = REDACTED
            messages_redacted += 1

    bookings_redacted = 0
    cancelled: list[dict] = []
    for booking in convo.bookings:
        changed = False
        if booking.patient_name != REDACTED:
            booking.patient_name = REDACTED
            booking.phone = REDACTED
            bookings_redacted += 1
            changed = True
        if booking.status != "cancelled":
            booking.status = "cancelled"
            changed = True
        # Only report the appointment the first time we erase it, so repeat
        # calls don't re-hit the calendar API or re-notify the owner.
        if changed:
            cancelled.append(
                {
                    "service": booking.service,
                    "start": booking.start_time,
                    "event_id": booking.calendar_event_id,
                }
            )

    db.commit()
    return {
        "conversation_id": conversation_id,
        "clinic_id": convo.clinic_id,
        "messages_redacted": messages_redacted,
        "bookings_redacted": bookings_redacted,
        "cancelled": cancelled,
    }


def _parse_iso(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def cleanup_expired_reservations(db: Session, now: datetime | None = None) -> None:
    """Delete reservations whose hold has expired."""
    now = now or datetime.now(timezone.utc)
    db.query(SlotReservation).filter(SlotReservation.expires_at < now).delete()
    db.commit()


def active_reservation_intervals(
    db: Session, clinic_id: str, now: datetime | None = None
) -> list[tuple[datetime, datetime]]:
    """Return (start, end) datetimes of non-expired reservations for a clinic.

    Used as extra 'busy' intervals when computing open slots, so a slot being
    booked by one conversation isn't offered to another.
    """
    now = now or datetime.now(timezone.utc)
    rows = (
        db.query(SlotReservation)
        .filter(SlotReservation.clinic_id == clinic_id, SlotReservation.expires_at >= now)
        .all()
    )
    intervals: list[tuple[datetime, datetime]] = []
    for row in rows:
        start = _parse_iso(row.start_time)
        end = _parse_iso(row.end_time)
        if start and end:
            intervals.append((start, end))
    return intervals


def reserve_slot(
    db: Session,
    clinic_id: str,
    start_iso: str,
    end_iso: str,
    now: datetime | None = None,
    ttl_min: int = RESERVATION_TTL_MIN,
) -> bool:
    """Atomically hold a slot. Returns False if already held (unique clash)."""
    now = now or datetime.now(timezone.utc)
    db.add(
        SlotReservation(
            clinic_id=clinic_id,
            start_time=start_iso,
            end_time=end_iso,
            expires_at=now + timedelta(minutes=ttl_min),
        )
    )
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def release_reservation(db: Session, clinic_id: str, start_iso: str) -> None:
    """Release a held slot (e.g. when the booking ultimately failed)."""
    db.query(SlotReservation).filter(
        SlotReservation.clinic_id == clinic_id, SlotReservation.start_time == start_iso
    ).delete()
    db.commit()
