"""Tests for the DB models and repository helpers (in-memory SQLite)."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from db import repository
from db.models import Base, Booking
from db.seed import seed_demo_clinic


def _session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()


def test_seed_and_clinic_to_config() -> None:
    db = _session()
    seed_demo_clinic(db)

    cfg = repository.get_clinic_config(db, "demo-clinic")
    assert cfg is not None
    assert cfg.id == "demo-clinic"
    # JSON round-trip restores int weekday keys and tuple hours
    assert cfg.working_hours[0] == ("09:00", "18:00")
    assert "Пломба" in cfg.services


def test_get_clinic_config_unknown() -> None:
    assert repository.get_clinic_config(_session(), "nope") is None


def test_conversation_messages_and_bookings_roundtrip() -> None:
    db = _session()
    seed_demo_clinic(db)

    convo = repository.get_or_create_conversation(db, None, "demo-clinic")
    repository.add_message(db, convo, "user", "здрасти")
    repository.add_message(db, convo, "assistant", "здравейте")
    repository.add_booking(
        db,
        convo,
        "demo-clinic",
        {
            "status": "confirmed",
            "name": "Иван",
            "phone": "0888",
            "service": "Преглед",
            "start": "2026-06-10T09:00:00",
            "event_id": "e1",
            "link": "https://x/e1",
        },
    )
    db.commit()

    assert repository.load_history(convo) == [
        {"role": "user", "content": "здрасти"},
        {"role": "assistant", "content": "здравейте"},
    ]
    booking = db.query(Booking).one()
    assert booking.patient_name == "Иван"
    assert booking.calendar_event_id == "e1"


def test_get_or_create_conversation_reuses_existing() -> None:
    db = _session()
    seed_demo_clinic(db)
    first = repository.get_or_create_conversation(db, None, "demo-clinic")
    again = repository.get_or_create_conversation(db, first.id, "demo-clinic")
    assert again.id == first.id
