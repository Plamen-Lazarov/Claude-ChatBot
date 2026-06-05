"""Tests for the GDPR right-to-erasure path.

Covers both ``repository.forget_conversation`` (the DB redaction) and the
``POST /api/conversations/{id}/forget`` endpoint (redaction + best-effort
calendar cancellation). The agent and Google Calendar are never touched: the
agent is monkeypatched and the CalendarService is replaced with a fake that
records (or refuses) cancellations.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agent.conversation as conversation_module
import api.main as main
from agent.service import AgentResult
from api.main import app
from db import repository
from db.models import Base, Booking, Message
from db.seed import seed_demo_clinic
from db.session import get_db

_BOOKING = {
    "status": "confirmed",
    "name": "Иван Петров",
    "phone": "0888123456",
    "service": "Преглед",
    "start": "2026-07-10T09:00:00+03:00",
    "event_id": "evt1",
    "link": "https://calendar.google.com/evt1",
}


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


def _make_conversation_with_booking(client, monkeypatch) -> str:
    """Drive one booking message through the webhook; return the conversation id."""
    monkeypatch.setattr(
        conversation_module,
        "run_conversation",
        lambda h, c, **kw: AgentResult("Готово!", bookings=[_BOOKING]),
    )
    resp = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "запиши ме"})
    assert resp.status_code == 200
    return resp.json()["conversation_id"]


# --- repository.forget_conversation ----------------------------------------


def test_forget_redacts_pii_and_returns_event_ids(make_session) -> None:
    with make_session() as db:
        convo = repository.get_or_create_conversation(db, None, "demo-clinic")
        repository.add_message(db, convo, "user", "Казвам се Иван, тел 0888123456")
        repository.add_message(db, convo, "assistant", "Записах Ви.")
        repository.add_booking(db, convo, "demo-clinic", _BOOKING)
        db.commit()
        cid = convo.id

    with make_session() as db:
        summary = repository.forget_conversation(db, cid)

    assert summary["messages_redacted"] == 2
    assert summary["bookings_redacted"] == 1
    assert summary["cancelled"] == [
        {"service": "Преглед", "start": "2026-07-10T09:00:00+03:00", "event_id": "evt1"}
    ]
    assert summary["clinic_id"] == "demo-clinic"

    with make_session() as db:
        assert all(m.content == "[redacted]" for m in db.query(Message).all())
        booking = db.query(Booking).one()
        assert booking.patient_name == "[redacted]"
        assert booking.phone == "[redacted]"
        assert booking.status == "cancelled"
        # Non-PII analytics fields are preserved.
        assert booking.service == "Преглед"
        assert booking.start_time == "2026-07-10T09:00:00+03:00"


def test_forget_is_idempotent(make_session) -> None:
    with make_session() as db:
        convo = repository.get_or_create_conversation(db, None, "demo-clinic")
        repository.add_message(db, convo, "user", "здравейте")
        repository.add_booking(db, convo, "demo-clinic", _BOOKING)
        db.commit()
        cid = convo.id

    with make_session() as db:
        repository.forget_conversation(db, cid)
    with make_session() as db:
        again = repository.forget_conversation(db, cid)

    assert again["messages_redacted"] == 0
    assert again["bookings_redacted"] == 0
    assert again["cancelled"] == []  # nothing left to cancel


def test_forget_unknown_conversation_returns_none(make_session) -> None:
    with make_session() as db:
        assert repository.forget_conversation(db, "does-not-exist") is None


# --- POST /api/conversations/{id}/forget -----------------------------------


def test_forget_endpoint_erases_and_cancels(client, make_session, monkeypatch) -> None:
    cancelled: list[str] = []
    notified: list[dict] = []

    class FakeCalendar:
        def __init__(self) -> None:
            pass

        def cancel_event(self, clinic, event_id) -> None:
            cancelled.append(event_id)

    class SpyNotifier:
        def notify_booking(self, clinic, booking) -> None:
            pass

        def notify_cancellation(self, clinic, cancellation) -> None:
            notified.append(cancellation)

    monkeypatch.setattr(main, "CalendarService", FakeCalendar)
    monkeypatch.setattr(main, "get_notifier", lambda: SpyNotifier())

    cid = _make_conversation_with_booking(client, monkeypatch)
    resp = client.post(f"/api/conversations/{cid}/forget")

    assert resp.status_code == 200
    data = resp.json()
    assert data["messages_redacted"] == 2
    assert data["bookings_redacted"] == 1
    assert data["appointments_cancelled"] == 1
    assert "изтрити" in data["detail"]
    assert cancelled == ["evt1"]
    # The owner is told the slot is free again, with non-PII details only.
    assert len(notified) == 1
    assert notified[0]["service"] == "Преглед"
    assert "name" not in notified[0]

    with make_session() as db:
        assert db.query(Booking).one().patient_name == "[redacted]"


def test_forget_endpoint_survives_calendar_failure(client, make_session, monkeypatch) -> None:
    class BoomCalendar:
        def __init__(self) -> None:
            raise RuntimeError("no google credentials in this environment")

    monkeypatch.setattr(main, "CalendarService", BoomCalendar)

    cid = _make_conversation_with_booking(client, monkeypatch)
    resp = client.post(f"/api/conversations/{cid}/forget")

    # Calendar is down, but the DB erasure (the legal obligation) still succeeds.
    assert resp.status_code == 200
    data = resp.json()
    assert data["appointments_cancelled"] == 0
    assert data["bookings_redacted"] == 1
    with make_session() as db:
        assert db.query(Booking).one().patient_name == "[redacted]"


def test_forget_endpoint_unknown_conversation_404(client) -> None:
    resp = client.post("/api/conversations/nope/forget")
    assert resp.status_code == 404
