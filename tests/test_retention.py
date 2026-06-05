"""Tests for the GDPR PII-scrub script."""

from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from db import repository
from db.models import Base, Booking, Message
from db.seed import seed_demo_clinic
from scripts.scrub_pii import scrub

NOW = datetime(2026, 6, 3, tzinfo=timezone.utc)


def _session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    seed_demo_clinic(db)
    return db


def _add_booking(db, start: str) -> None:
    convo = repository.get_or_create_conversation(db, None, "demo-clinic")
    repository.add_message(db, convo, "user", "Иван Петров, 0888123456")
    repository.add_booking(
        db,
        convo,
        "demo-clinic",
        {
            "status": "confirmed",
            "name": "Иван Петров",
            "phone": "0888123456",
            "service": "Преглед",
            "start": start,
            "event_id": "e1",
            "consent_confirmed": True,
        },
    )
    db.commit()


def test_scrub_redacts_old_pii() -> None:
    db = _session()
    _add_booking(db, "2020-01-01T09:00:00+00:00")  # well past retention

    result = scrub(db, now=NOW, retention_days=90)

    assert result["bookings_scrubbed"] == 1
    assert result["messages_scrubbed"] == 1
    booking = db.query(Booking).one()
    assert booking.patient_name == "[redacted]"
    assert booking.phone == "[redacted]"
    assert db.query(Message).one().content == "[redacted]"
    # non-PII kept
    assert booking.service == "Преглед"


def test_scrub_keeps_recent_pii() -> None:
    db = _session()
    _add_booking(db, "2026-06-01T09:00:00+00:00")  # within retention

    result = scrub(db, now=NOW, retention_days=90)

    assert result["bookings_scrubbed"] == 0
    assert db.query(Booking).one().patient_name == "Иван Петров"


def test_scrub_dry_run_makes_no_changes() -> None:
    db = _session()
    _add_booking(db, "2020-01-01T09:00:00+00:00")

    result = scrub(db, now=NOW, retention_days=90, dry_run=True)

    assert result["bookings_scrubbed"] == 1  # would scrub
    assert db.query(Booking).one().patient_name == "Иван Петров"  # but didn't
