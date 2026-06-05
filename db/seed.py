"""Seed baseline data.

For the MVP we insert the in-code demo clinic so the app has something to serve
on first run. Idempotent: does nothing if the clinic already exists.
"""

from sqlalchemy.orm import Session

from agent.clinic_config import DEMO_CLINIC
from db.models import Clinic


def seed_demo_clinic(db: Session) -> None:
    """Insert the demo clinic if it isn't already in the database."""
    if db.get(Clinic, DEMO_CLINIC.id) is not None:
        return
    db.add(
        Clinic(
            id=DEMO_CLINIC.id,
            name=DEMO_CLINIC.name,
            timezone=DEMO_CLINIC.timezone,
            # store weekday keys as strings (JSON) + lists
            working_hours={str(k): list(v) for k, v in DEMO_CLINIC.working_hours.items()},
            appointment_length_min=DEMO_CLINIC.appointment_length_min,
            buffer_min=DEMO_CLINIC.buffer_min,
            services=list(DEMO_CLINIC.services),
            google_calendar_id=DEMO_CLINIC.google_calendar_id,
            phone=DEMO_CLINIC.phone,
            owner_email=DEMO_CLINIC.owner_email,
            owner_phone=DEMO_CLINIC.owner_phone,
        )
    )
    db.commit()
