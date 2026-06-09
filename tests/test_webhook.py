"""Tests for the /api/messages webhook (DB-backed).

The agent (``run_conversation``) is monkeypatched so these tests don't touch
the Anthropic API or Google. A fresh in-memory SQLite database is wired in via
the ``get_db`` dependency override, so we test the endpoint, persistence and
the ConversationService together.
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
from db.models import Base, Booking
from db.seed import seed_demo_clinic
from db.session import get_db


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
    main.limiter.enabled = False  # don't rate-limit the ordinary tests
    # No `with` — we don't run lifespan, so the real clinicbot.db is never touched.
    yield TestClient(app)
    app.dependency_overrides.clear()
    main.limiter.enabled = True


def test_post_message_returns_reply(client, monkeypatch) -> None:
    monkeypatch.setattr(
        conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("Здравейте! Как мога да помогна?")
    )
    resp = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "Здравейте"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["reply"].startswith("Здравейте")
    assert data["conversation_id"]


def test_conversation_history_persists(client, monkeypatch) -> None:
    monkeypatch.setattr(
        conversation_module, "run_conversation", lambda h, c, **kw: AgentResult(f"len={len(h)}")
    )
    first = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "edno"})
    convo_id = first.json()["conversation_id"]
    assert first.json()["reply"] == "len=1"  # just the first user message

    second = client.post(
        "/api/messages",
        json={"clinic_id": "demo-clinic", "message": "dve", "conversation_id": convo_id},
    )
    # user1 + assistant1 + user2 were loaded from the DB when the agent ran
    assert second.json()["reply"] == "len=3"
    assert second.json()["conversation_id"] == convo_id


def test_booking_is_persisted(client, make_session, monkeypatch) -> None:
    booking = {
        "status": "confirmed",
        "name": "Иван Петров",
        "phone": "0888123456",
        "service": "Преглед",
        "start": "2026-06-10T09:00:00+03:00",
        "event_id": "evt1",
        "link": "https://calendar.google.com/evt1",
    }
    monkeypatch.setattr(
        conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("Готово!", bookings=[booking])
    )
    resp = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "запиши ме"})
    assert resp.status_code == 200

    with make_session() as db:
        rows = db.query(Booking).all()
        assert len(rows) == 1
        assert rows[0].patient_name == "Иван Петров"
        assert rows[0].calendar_event_id == "evt1"


def test_unknown_clinic_returns_404(client) -> None:
    resp = client.post("/api/messages", json={"clinic_id": "nope", "message": "hi"})
    assert resp.status_code == 404


def test_message_too_long_rejected(client) -> None:
    resp = client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "x" * 2001})
    assert resp.status_code == 422  # pydantic max_length validation


def test_root_serves_widget(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "ClinicBot" in resp.text


def test_widget_has_privacy_controls(client) -> None:
    """The widget must show a GDPR notice and a working 'delete my data' control."""
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'id="forget"' in resp.text
    assert "Изтрий данните ми" in resp.text  # delete-my-data button
    assert "/forget" in resp.text  # calls the erasure endpoint


def test_rate_limit_returns_429(client, monkeypatch) -> None:
    monkeypatch.setattr(conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("ok"))
    main.limiter.enabled = True  # the fixture disables it by default
    try:
        statuses = [
            client.post("/api/messages", json={"clinic_id": "demo-clinic", "message": "hi"}).status_code
            for _ in range(35)
        ]
    finally:
        main.limiter.enabled = False
    assert 200 in statuses  # some succeed
    assert 429 in statuses  # then the 30/hour limit kicks in
