"""Tests for the slot-reservation lock (TOCTOU double-booking guard)."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent.clinic_config import DEMO_CLINIC
from agent.tools import book_appointment
from db import repository
from db.models import Base
from db.seed import seed_demo_clinic

NOW = datetime(2026, 6, 3, tzinfo=timezone.utc)
START = "2026-06-10T09:00:00+03:00"
END = "2026-06-10T09:30:00+03:00"


class _FakeCalendar:
    def book_appointment(self, clinic, *, name, phone, when, service):
        return {"id": "evt1", "htmlLink": "https://x/evt1", "start": START, "end": END}


def _session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    seed_demo_clinic(db)
    return db


def test_reserve_slot_is_exclusive() -> None:
    db = _session()
    assert repository.reserve_slot(db, "demo-clinic", START, END, now=NOW) is True
    # second attempt at the same slot is rejected by the unique constraint
    assert repository.reserve_slot(db, "demo-clinic", START, END, now=NOW) is False


def test_active_intervals_and_cleanup() -> None:
    db = _session()
    repository.reserve_slot(db, "demo-clinic", START, END, now=NOW, ttl_min=5)

    assert len(repository.active_reservation_intervals(db, "demo-clinic", now=NOW)) == 1
    # past the TTL, the hold is cleaned up and no longer counts
    later = NOW + timedelta(minutes=10)
    repository.cleanup_expired_reservations(db, now=later)
    assert repository.active_reservation_intervals(db, "demo-clinic", now=later) == []


def test_book_tool_blocks_when_slot_already_reserved() -> None:
    db = _session()
    # someone else holds 2026-06-10 09:00 (Sofia, +03:00)
    repository.reserve_slot(db, "demo-clinic", START, END)

    result = book_appointment(
        {
            "name": "Иван Петров",
            "phone": "0888123456",
            "datetime": "2026-06-10T09:00:00",  # normalized to +03:00 by the tool
            "service": "Профилактичен преглед",
            "consent_confirmed": True,
        },
        DEMO_CLINIC,
        _FakeCalendar(),
        db,
    )
    assert result["status"] == "unavailable"
