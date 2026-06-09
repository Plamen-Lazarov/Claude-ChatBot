"""Tests for patient-initiated rescheduling.

Covers ``repository.update_booking_time``, the ``CalendarService.reschedule_event``
calendar move (own-slot exclusion, busy/past/off-hours rejection), the
``reschedule_appointment`` agent tool (not-found / single / multiple /
disambiguate / slot-held / calendar failure, with reservation cleanup), and the
full webhook path (the agent is monkeypatched; the booking's time is updated in
the DB and the owner is notified).
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from zoneinfo import ZoneInfo

import agent.conversation as conversation_module
import api.main as main
from agent.clinic_config import ClinicConfig
from agent.service import AgentResult
from agent.tools import reschedule_appointment
from api.main import app
from calendar_service.service import CalendarService, SlotUnavailable
from db import repository
from db.models import Base, Booking, SlotReservation
from db.seed import seed_demo_clinic
from db.session import get_db

SOFIA = ZoneInfo("Europe/Sofia")
# Far-future so they're "upcoming" regardless of the test clock.
FUTURE = "2030-09-02T10:00:00+03:00"
FUTURE_2 = "2030-09-03T11:00:00+03:00"
NEW = "2030-09-05T14:00:00+03:00"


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


def _reservations(db, start_iso: str) -> int:
    return (
        db.query(SlotReservation)
        .filter(SlotReservation.clinic_id == "demo-clinic", SlotReservation.start_time == start_iso)
        .count()
    )


class _FakeCalendar:
    """Duck-typed CalendarService that records reschedule_event calls."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def reschedule_event(self, clinic, event_id, *, when, old_start=None, now=None) -> dict:
        self.calls.append({"event_id": event_id, "when": when, "old_start": old_start})
        end = when + timedelta(minutes=clinic.appointment_length_min)
        return {
            "id": event_id,
            "htmlLink": f"https://calendar.google.com/{event_id}",
            "start": when.isoformat(),
            "end": end.isoformat(),
        }


# --- repository -------------------------------------------------------------


def test_update_booking_time(make_session) -> None:
    with make_session() as db:
        booking = _add_booking(db, phone="0888", start=FUTURE)
        repository.update_booking_time(db, booking.id, NEW, link="https://new/link")
        db.commit()
        moved = db.get(Booking, booking.id)
        assert moved.start_time == NEW
        assert moved.calendar_link == "https://new/link"


# --- reschedule_appointment tool -------------------------------------------


def test_reschedule_requires_phone(make_session) -> None:
    with make_session() as db:
        clinic = repository.get_clinic_config(db, "demo-clinic")
        result = reschedule_appointment({"new_datetime": NEW}, clinic, _FakeCalendar(), db)
        assert result["status"] == "error"


def test_reschedule_requires_valid_new_datetime(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE)
        clinic = repository.get_clinic_config(db, "demo-clinic")
        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": "not-a-date"}, clinic, _FakeCalendar(), db
        )
        assert result["status"] == "error"


def test_reschedule_not_found(make_session) -> None:
    with make_session() as db:
        clinic = repository.get_clinic_config(db, "demo-clinic")
        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, _FakeCalendar(), db
        )
        assert result["status"] == "not_found"


def test_reschedule_single(make_session) -> None:
    with make_session() as db:
        booking = _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")
        cal = _FakeCalendar()

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, cal, db
        )

        assert result["status"] == "rescheduled"
        assert result["booking_id"] == booking.id
        assert result["old_start"] == FUTURE
        assert result["start"] == NEW
        assert result["link"] == "https://calendar.google.com/evt1"
        # The calendar move was asked to ignore the booking's own old slot.
        assert cal.calls[0]["event_id"] == "evt1"
        assert cal.calls[0]["old_start"] == datetime.fromisoformat(FUTURE)


def test_reschedule_without_event_id_skips_calendar(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id=None)
        clinic = repository.get_clinic_config(db, "demo-clinic")
        cal = _FakeCalendar()

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, cal, db
        )

        assert result["status"] == "rescheduled"
        assert result["start"] == NEW
        assert cal.calls == []  # nothing to move on the calendar


def test_reschedule_multiple_without_current_datetime(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="a")
        _add_booking(db, phone="0888", start=FUTURE_2, event_id="b")
        clinic = repository.get_clinic_config(db, "demo-clinic")

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, _FakeCalendar(), db
        )

        assert result["status"] == "multiple"
        assert len(result["appointments"]) == 2


def test_reschedule_multiple_disambiguated_by_current_datetime(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="a")
        _add_booking(db, phone="0888", start=FUTURE_2, event_id="b")
        clinic = repository.get_clinic_config(db, "demo-clinic")
        cal = _FakeCalendar()

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW, "current_datetime": FUTURE_2}, clinic, cal, db
        )

        assert result["status"] == "rescheduled"
        assert cal.calls[0]["event_id"] == "b"


def test_reschedule_slot_already_held_is_unavailable(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")
        # Someone else is mid-booking the target slot.
        assert repository.reserve_slot(db, "demo-clinic", NEW, NEW)
        cal = _FakeCalendar()

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, cal, db
        )

        assert result["status"] == "unavailable"
        assert cal.calls == []  # never reached the calendar
        assert _reservations(db, NEW) == 1  # the other party's hold is untouched


def test_reschedule_unavailable_releases_reservation(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")

        class _Unavailable:
            def reschedule_event(self, clinic, event_id, *, when, old_start=None, now=None):
                raise SlotUnavailable("Този час вече е зает.")

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, _Unavailable(), db
        )

        assert result["status"] == "unavailable"
        assert _reservations(db, NEW) == 0  # our hold was released


def test_reschedule_calendar_failure_releases_reservation(make_session) -> None:
    with make_session() as db:
        _add_booking(db, phone="0888", start=FUTURE, event_id="evt1")
        clinic = repository.get_clinic_config(db, "demo-clinic")

        class _Boom:
            def reschedule_event(self, clinic, event_id, *, when, old_start=None, now=None):
                raise RuntimeError("calendar api down")

        result = reschedule_appointment(
            {"phone": "0888", "new_datetime": NEW}, clinic, _Boom(), db
        )

        assert result["status"] == "error"
        assert _reservations(db, NEW) == 0  # our hold was released


# --- CalendarService.reschedule_event with a fake Google client -------------

NOW = datetime(2026, 6, 2, 9, 0, tzinfo=SOFIA)


def _clinic(**overrides) -> ClinicConfig:
    base = dict(
        id="c1",
        name="Test Clinic",
        timezone="Europe/Sofia",
        working_hours={wd: ("09:00", "12:00") for wd in range(7)},  # every day 09–12
        appointment_length_min=30,
        buffer_min=0,
        google_calendar_id="cal@example.com",
    )
    base.update(overrides)
    return ClinicConfig(**base)


class _Exec:
    def __init__(self, result) -> None:
        self._result = result

    def execute(self):
        return self._result


class _FreeBusy:
    def __init__(self, result, recorder) -> None:
        self._result, self._recorder = result, recorder

    def query(self, body):
        self._recorder["freebusy_body"] = body
        return _Exec(self._result)


class _Events:
    def __init__(self, result, recorder) -> None:
        self._result, self._recorder = result, recorder

    def patch(self, calendarId, eventId, body):  # noqa: N803 - matches Google API kwarg
        self._recorder["patch"] = {"calendarId": calendarId, "eventId": eventId, "body": body}
        return _Exec(self._result)


class FakeGoogleClient:
    def __init__(self, busy_result, patch_result) -> None:
        self.recorder: dict = {}
        self._fb = _FreeBusy(busy_result, self.recorder)
        self._ev = _Events(patch_result, self.recorder)

    def freebusy(self):
        return self._fb

    def events(self):
        return self._ev


def _busy(calendar_id, intervals) -> dict:
    return {"calendars": {calendar_id: {"busy": [{"start": s, "end": e} for s, e in intervals]}}}


def test_reschedule_event_patches_time() -> None:
    clinic = _clinic()
    client = FakeGoogleClient(
        busy_result={}, patch_result={"id": "evt9", "htmlLink": "https://cal/evt9"}
    )
    svc = CalendarService(client=client)

    result = svc.reschedule_event(
        clinic,
        "evt9",
        when=datetime(2026, 6, 10, 10, 0, tzinfo=SOFIA),
        old_start=datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA),
        now=NOW,
    )

    assert result["id"] == "evt9"
    assert result["end"] == "2026-06-10T10:30:00+03:00"
    assert client.recorder["patch"]["eventId"] == "evt9"
    assert client.recorder["patch"]["body"]["start"]["timeZone"] == "Europe/Sofia"


def test_reschedule_event_excludes_own_slot() -> None:
    # The booking's current slot (10:00–10:30) shows as busy, but moving onto an
    # overlapping new time (10:15) must succeed because we exclude our own event.
    clinic = _clinic()
    busy_result = _busy("cal@example.com", [("2026-06-10T10:00:00+03:00", "2026-06-10T10:30:00+03:00")])
    svc = CalendarService(client=FakeGoogleClient(busy_result, {"id": "evt9"}))

    result = svc.reschedule_event(
        clinic,
        "evt9",
        when=datetime(2026, 6, 10, 10, 15, tzinfo=SOFIA),
        old_start=datetime(2026, 6, 10, 10, 0, tzinfo=SOFIA),
        now=NOW,
    )

    assert result["start"] == "2026-06-10T10:15:00+03:00"


def test_reschedule_event_rejects_other_busy_slot() -> None:
    # A *different* appointment occupies the target — must refuse.
    clinic = _clinic()
    busy_result = _busy("cal@example.com", [("2026-06-10T11:00:00+03:00", "2026-06-10T11:30:00+03:00")])
    svc = CalendarService(client=FakeGoogleClient(busy_result, {}))

    with pytest.raises(SlotUnavailable):
        svc.reschedule_event(
            clinic,
            "evt9",
            when=datetime(2026, 6, 10, 11, 0, tzinfo=SOFIA),
            old_start=datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA),
            now=NOW,
        )


def test_reschedule_event_rejects_outside_working_hours() -> None:
    clinic = _clinic()
    svc = CalendarService(client=FakeGoogleClient({}, {}))

    with pytest.raises(SlotUnavailable):
        svc.reschedule_event(
            clinic,
            "evt9",
            when=datetime(2026, 6, 10, 20, 0, tzinfo=SOFIA),  # clinic closes 12:00
            now=NOW,
        )


def test_reschedule_event_rejects_past() -> None:
    clinic = _clinic()
    svc = CalendarService(client=FakeGoogleClient({}, {}))

    with pytest.raises(SlotUnavailable):
        svc.reschedule_event(
            clinic,
            "evt9",
            when=datetime(2026, 6, 1, 9, 0, tzinfo=SOFIA),  # before NOW
            now=NOW,
        )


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


def test_reschedule_persists_and_notifies(client, make_session, monkeypatch) -> None:
    with make_session() as db:
        booking_id = _add_booking(db, phone="0888", start=FUTURE, event_id="evt1").id

    notified: list[dict] = []

    class SpyNotifier:
        def notify_booking(self, clinic, booking) -> None:
            pass

        def notify_reschedule(self, clinic, reschedule) -> None:
            notified.append(reschedule)

    monkeypatch.setattr(conversation_module, "get_notifier", lambda: SpyNotifier())

    reschedule = {
        "booking_id": booking_id,
        "service": "Преглед",
        "name": "Иван",
        "phone": "0888",
        "old_start": FUTURE,
        "start": NEW,
        "link": "https://cal/evt1",
    }
    monkeypatch.setattr(
        conversation_module,
        "run_conversation",
        lambda h, c, **kw: AgentResult("Преместих часа Ви.", reschedules=[reschedule]),
    )

    resp = client.post(
        "/api/messages", json={"clinic_id": "demo-clinic", "message": "премести часа ми"}
    )
    assert resp.status_code == 200

    with make_session() as db:
        moved = db.get(Booking, booking_id)
        assert moved.start_time == NEW
        assert moved.calendar_link == "https://cal/evt1"
    assert len(notified) == 1
    assert notified[0]["start"] == NEW
