"""Tests for CalendarService and the pure slot-computation function.

A fake Google client mimics the chained ``freebusy().query().execute()`` and
``events().insert().execute()`` calls, so nothing touches the network.
"""

from datetime import date, datetime

import pytest
from googleapiclient.errors import HttpError
from zoneinfo import ZoneInfo

from agent.clinic_config import ClinicConfig
from calendar_service.service import CalendarService, SlotUnavailable, compute_open_slots

SOFIA = ZoneInfo("Europe/Sofia")
# A fixed "now" so tests don't depend on the real clock.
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


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


# --- compute_open_slots (pure) ---------------------------------------------


def test_compute_open_slots_excludes_busy() -> None:
    clinic = _clinic()
    busy = [(_dt("2026-06-10T10:00:00+03:00"), _dt("2026-06-10T10:30:00+03:00"))]
    now = datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA)

    slots = compute_open_slots(clinic, date(2026, 6, 10), date(2026, 6, 10), busy, now=now)

    starts = [s.strftime("%H:%M") for s in slots]
    assert starts == ["09:00", "09:30", "10:30", "11:00", "11:30"]  # 10:00 removed


def test_compute_open_slots_applies_buffer() -> None:
    clinic = _clinic(buffer_min=15)
    busy = [(_dt("2026-06-10T10:00:00+03:00"), _dt("2026-06-10T10:30:00+03:00"))]
    now = datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA)

    slots = compute_open_slots(clinic, date(2026, 6, 10), date(2026, 6, 10), busy, now=now)

    # buffer expands busy to 09:45–10:45, removing 09:30, 10:00 and 10:30
    assert [s.strftime("%H:%M") for s in slots] == ["09:00", "11:00", "11:30"]


def test_compute_open_slots_skips_past() -> None:
    clinic = _clinic()
    now = datetime(2026, 6, 10, 10, 15, tzinfo=SOFIA)

    slots = compute_open_slots(clinic, date(2026, 6, 10), date(2026, 6, 10), [], now=now)

    assert [s.strftime("%H:%M") for s in slots] == ["10:30", "11:00", "11:30"]


# --- CalendarService with a fake Google client -----------------------------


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

    def insert(self, calendarId, body):  # noqa: N803 - matches Google API kwarg
        self._recorder["insert"] = {"calendarId": calendarId, "body": body}
        return _Exec(self._result)

    def delete(self, calendarId, eventId):  # noqa: N803 - matches Google API kwarg
        self._recorder["delete"] = {"calendarId": calendarId, "eventId": eventId}
        return _Exec(None)


class FakeGoogleClient:
    def __init__(self, busy_result, insert_result) -> None:
        self.recorder: dict = {}
        self._fb = _FreeBusy(busy_result, self.recorder)
        self._ev = _Events(insert_result, self.recorder)

    def freebusy(self):
        return self._fb

    def events(self):
        return self._ev


def _busy(calendar_id, intervals) -> dict:
    return {"calendars": {calendar_id: {"busy": [{"start": s, "end": e} for s, e in intervals]}}}


def test_check_availability_reads_freebusy() -> None:
    clinic = _clinic()
    busy_result = _busy("cal@example.com", [("2026-06-10T10:00:00+03:00", "2026-06-10T10:30:00+03:00")])
    client = FakeGoogleClient(busy_result, {})
    svc = CalendarService(client=client)

    slots = svc.check_availability(
        clinic, date(2026, 6, 10), now=datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA)
    )

    assert [s.strftime("%H:%M") for s in slots] == ["09:00", "09:30", "10:30", "11:00", "11:30"]
    assert client.recorder["freebusy_body"]["items"] == [{"id": "cal@example.com"}]
    assert "timeMin" in client.recorder["freebusy_body"]


def test_book_appointment_inserts_event() -> None:
    clinic = _clinic()
    client = FakeGoogleClient(
        busy_result={}, insert_result={"id": "evt9", "htmlLink": "https://calendar.google.com/evt9"}
    )
    svc = CalendarService(client=client)

    result = svc.book_appointment(
        clinic,
        name="Иван Петров",
        phone="0888123456",
        when=datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA),
        service="Преглед",
        now=NOW,
    )

    assert result["id"] == "evt9"
    assert result["htmlLink"].startswith("https://")
    assert result["end"] == "2026-06-10T09:30:00+03:00"  # 30-min appointment
    body = client.recorder["insert"]["body"]
    assert client.recorder["insert"]["calendarId"] == "cal@example.com"
    assert "Иван Петров" in body["summary"] and "Преглед" in body["summary"]
    assert body["start"]["timeZone"] == "Europe/Sofia"


def test_book_appointment_rejects_busy_slot() -> None:
    clinic = _clinic()
    busy_result = _busy("cal@example.com", [("2026-06-10T09:00:00+03:00", "2026-06-10T09:30:00+03:00")])
    svc = CalendarService(client=FakeGoogleClient(busy_result, {}))

    with pytest.raises(SlotUnavailable):
        svc.book_appointment(
            clinic,
            name="Иван",
            phone="0888",
            when=datetime(2026, 6, 10, 9, 0, tzinfo=SOFIA),
            service="Преглед",
            now=NOW,
        )


def test_book_appointment_rejects_outside_working_hours() -> None:
    clinic = _clinic()
    svc = CalendarService(client=FakeGoogleClient({}, {}))

    with pytest.raises(SlotUnavailable):
        svc.book_appointment(
            clinic,
            name="Иван",
            phone="0888",
            when=datetime(2026, 6, 10, 20, 0, tzinfo=SOFIA),  # clinic closes 12:00
            service="Преглед",
            now=NOW,
        )


def test_book_appointment_rejects_past() -> None:
    clinic = _clinic()
    svc = CalendarService(client=FakeGoogleClient({}, {}))

    with pytest.raises(SlotUnavailable):
        svc.book_appointment(
            clinic,
            name="Иван",
            phone="0888",
            when=datetime(2026, 6, 1, 9, 0, tzinfo=SOFIA),  # before NOW
            service="Преглед",
            now=NOW,
        )


# --- cancel_event (GDPR erasure / cancellation) ----------------------------


class _FakeResp:
    """Minimal stand-in for an httplib2 response, enough to build an HttpError."""

    def __init__(self, status: int) -> None:
        self.status = status
        self.reason = "x"


class _RaisingClient:
    """A Google client whose events().delete().execute() raises a given error."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def events(self):
        return self

    def delete(self, calendarId, eventId):  # noqa: N803 - matches Google API kwarg
        return self

    def execute(self):
        raise self._exc


def test_cancel_event_deletes() -> None:
    client = FakeGoogleClient(busy_result={}, insert_result={})
    svc = CalendarService(client=client)

    svc.cancel_event(_clinic(), "evt9")

    assert client.recorder["delete"] == {"calendarId": "cal@example.com", "eventId": "evt9"}


def test_cancel_event_ignores_already_deleted() -> None:
    # A 410 (Gone) / 404 means the event is already removed — treat as success.
    svc = CalendarService(client=_RaisingClient(HttpError(_FakeResp(410), b"{}")))
    svc.cancel_event(_clinic(), "evt9")  # must not raise


def test_cancel_event_propagates_other_errors() -> None:
    svc = CalendarService(client=_RaisingClient(HttpError(_FakeResp(500), b"{}")))
    with pytest.raises(HttpError):
        svc.cancel_event(_clinic(), "evt9")
