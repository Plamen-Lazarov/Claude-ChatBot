"""Data-access helpers.

All ORM queries live here so the rest of the app talks to plain functions and
the ``ClinicConfig`` shape the agent already understands.
"""

import uuid

from sqlalchemy.orm import Session

from agent.clinic_config import ClinicConfig
from db.models import Booking, Clinic, Conversation, Message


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
