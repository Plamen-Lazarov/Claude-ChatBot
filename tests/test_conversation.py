"""Tests for ConversationService orchestration + owner notification.

Uses an in-memory DB and a fake agent (monkeypatched ``run_conversation``) so
nothing hits Anthropic or Google.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agent.conversation as conversation_module
from agent.conversation import ConversationService
from agent.service import AgentResult
from db import repository
from db.models import Base, Booking
from db.seed import seed_demo_clinic
from notifications.base import Notifier

_BOOKING = {
    "status": "confirmed",
    "name": "Иван Петров",
    "phone": "0888123456",
    "service": "Преглед",
    "start": "2026-06-10T09:00:00+03:00",
    "event_id": "evt1",
    "link": "https://calendar.google.com/evt1",
}


def _session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    seed_demo_clinic(db)
    return db


class _SpyNotifier(Notifier):
    def __init__(self, raises=False) -> None:
        self.calls: list = []
        self._raises = raises

    def notify_booking(self, clinic, booking) -> None:
        self.calls.append((clinic.id, booking))
        if self._raises:
            raise RuntimeError("smtp down")


def test_handle_persists_and_notifies(monkeypatch) -> None:
    monkeypatch.setattr(
        conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("Готово!", bookings=[_BOOKING])
    )
    db = _session()
    clinic = repository.get_clinic_config(db, "demo-clinic")
    spy = _SpyNotifier()

    convo_id, reply = ConversationService(db, notifier=spy).handle(clinic, None, "запиши ме")

    assert reply == "Готово!"
    assert convo_id
    assert db.query(Booking).count() == 1
    assert len(spy.calls) == 1
    assert spy.calls[0][0] == "demo-clinic"
    assert spy.calls[0][1]["event_id"] == "evt1"


def test_notification_failure_does_not_break_booking(monkeypatch) -> None:
    monkeypatch.setattr(
        conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("Готово!", bookings=[_BOOKING])
    )
    db = _session()
    clinic = repository.get_clinic_config(db, "demo-clinic")

    # Notifier raises, but the call should still succeed and persist the booking.
    _, reply = ConversationService(db, notifier=_SpyNotifier(raises=True)).handle(clinic, None, "запиши ме")

    assert reply == "Готово!"
    assert db.query(Booking).count() == 1


def test_no_booking_means_no_notification(monkeypatch) -> None:
    monkeypatch.setattr(conversation_module, "run_conversation", lambda h, c, **kw: AgentResult("Здравейте!"))
    db = _session()
    clinic = repository.get_clinic_config(db, "demo-clinic")
    spy = _SpyNotifier()

    ConversationService(db, notifier=spy).handle(clinic, None, "здрасти")

    assert spy.calls == []
    assert db.query(Booking).count() == 0
