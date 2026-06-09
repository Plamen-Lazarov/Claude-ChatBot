"""Tests for patient-initiated cancellation.

Covers ``repository.find_active_bookings`` / ``mark_booking_cancelled``, the
``cancel_appointment`` agent tool (not-found / single / multiple / disambiguate /
calendar failure), and the full webhook path (the agent is monkeypatched; the
booking is marked cancelled in the DB and the owner is notified).
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agent.conversation as conversation_module
import api.main as main
from agent.service import AgentResult
from agent.tools import cancel_appointment
from api.main import app
from db import repository
from db.models import Base, Booking
from db.seed import seed_demo_clinic
from db.session import get_db

# Far-future so they're "upcoming" regardless of the test clock; one clearly past.
FUTURE = "2030-09-01T10:00:00+03:00"
FUTURE_2 = "2030-09-02T11:00:00+03:00"
PAST = "2020-01-01T10:00:00+03:00"


@pytest.fixture
def make_session():
    """A sessionmaker bound to a fresh in-memory DB, seeded with the demo clinic."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as db:
        seed_demo_clinic(db)
    return Session


def _add_booking(
    db, *, phone, start, status="confirmed", service="Преглед", event_id="evt", name="Иван"
) -> Booking:
    convo = repository.get_or_create_conversation(db, None, "demo-clinic")
    booking = Booking(
        conversation_id=convo.id,
        clinic_id="demo-clinic",
        patient_name=name,
        phone=phone,
        service=service,
        start_time=start,
        calendar_event_id=event_id,
        status=status,
        consent_given=True,
    )
    db.add(booking)
    db.commit()
    return booking


class _FakeCalendar:
    """Duck-typed CalendarService that records cancel_event calls."""

    def __init__(self) -> None:
        self.cancelled: list[str] = []

    def cancel_event(self, clinic, event_id) -> None:
        self.cancelled.append(event_id)


# --- repository -------------------------------------------------------------


def test_find_active_bookings_filters(make_session) -> None:
    with make_session() as db:
        keep = _add_booking(db, phone="0888", start=FUTURE, event_id="keep")
        _add_booking(db, phone="0888", start=PAST, event_id="past")  # past
        _add_booking(db, phone="0888", start=FUTURE, status="cancelled", event_id="cx")
        _add_booking(db, phone="0999", start=FUTURE, event_id="other")  # different phone

        found = repository.find_active_bookings(db, "demo-clinic", "0888")

        assert [b.calendar_event_id for b in found] == ["keep"]
        assert found[0].id == keep.id


def test_find_active_bookings_sorted_soonest_first(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE_2, event_id="later")
        _add_booking(db, phone="0888", start=FUTURE, event_id="sooner")

        found = repository.find_active_bookings(db, "demo-clinic", "0888")

        assert [b.calendar_event_id for b in found] == ["sooner", "later"]


def test_mark_booking_cancelled(make_session) -> None:
    with make_session() as db:
        booking = _add_booking(db, phone="0888", start=FUTURE)
        repository.mark_booking_cancelled(db, booking.id)
        db.commit()
        assert db.get(Booking, booking.id).status == "cancelled"


# --- cancel_appointment tool ------------------------------------------------


def test_cancel_requires_phone(make_session) -> None:
    with make_session() as db:
        clinic = repository.get_clinic_config(db, "demo-clinic")
        result = cancel_appointment({}, clinic, _FakeCalendar(), db)
        assert result["status"] == "error"


def test_cancel_not_found(make_session) -> None:
    with make_session() as db:
        clinic = repository.get_clinic_config(db, "demo-clinic")
        result = cancel_appointment({"phone": "0888"}, clinic, _FakeCalendar(), db)
        assert result["status"] == "not_found"


def test_cancel_single(make_session) -> None:
    with make_session() as db:
        booking = _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")
        cal = _FakeCalendar()

        result = cancel_appointment({"phone": "0888"}, clinic, cal, db)

        assert result["status"] == "cancelled"
        assert result["booking_id"] == booking.id
        assert result["service"] == "Преглед"
        assert result["start"] == FUTURE
        assert cal.cancelled == ["evt1"]


def test_cancel_multiple_without_datetime(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="a")
        _add_booking(db, phone="0888", start=FUTURE_2, event_id="b")
        clinic = repository.get_clinic_config(db, "demo-clinic")

        result = cancel_appointment({"phone": "0888"}, clinic, _FakeCalendar(), db)

        assert result["status"] == "multiple"
        assert len(result["appointments"]) == 2


def test_cancel_multiple_disambiguated_by_datetime(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="a")
        _add_booking(db, phone="0888", start=FUTURE_2, event_id="b")
        clinic = repository.get_clinic_config(db, "demo-clinic")
        cal = _FakeCalendar()

        result = cancel_appointment({"phone": "0888", "datetime": FUTURE_2}, clinic, cal, db)

        assert result["status"] == "cancelled"
        assert cal.cancelled == ["b"]


def test_cancel_calendar_failure_returns_error(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")

        class BoomCalendar:
            def cancel_event(self, clinic, event_id):
                raise RuntimeError("calendar api down")

        result = cancel_appointment({"phone": "0888"}, clinic, BoomCalendar(), db)
        assert result["status"] == "error"


# --- full webhook path ------------------------------------------------------


@pytest.fixture
def client(make_session):
    def override_get_db():
        db = make_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    main.limiter.enabled = False
    yield TestClient(app)
    app.dependency_overrides.clear()
    main.limiter.enabled = True


def test_cancellation_persists_and_notifies(client, make_session, monkeypatch) -> None:
    with make_session() as db:
        booking_id = _add_booking(db, phone="0888", start=FUTURE, event_id="evt1").id

    notified: list[dict] = []

    class SpyNotifier:
        def notify_booking(self, clinic, booking) -> None:
            pass

        def notify_cancellation(self, clinic, cancellation) -> None:
            notified.append(cancellation)

    monkeypatch.setattr(conversation_module, "get_notifier", lambda: SpyNotifier())

    cancellation = {"booking_id": booking_id, "service": "Преглед", "start": FUTURE, "phone": "0888"}
    monkeypatch.setattr(
        conversation_module,
        "run_conversation",
        lambda h, c, **kw: AgentResult("Отмених часа Ви.", cancellations=[cancellation]),
    )

    resp = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "отмени часа ми"})
    assert resp.status_code == 200

    with make_session() as db:
        assert db.get(Booking, booking_id).status == "cancelled"
    assert len(notified) == 1
    assert notified[0]["service"] == "Преглед"
