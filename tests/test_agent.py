"""Tests for the booking agent and its tools.

The Anthropic API is faked (no key or network needed): the fake client returns
a scripted tool_use response, then a final text response, so we exercise the
real tool-use loop deterministically. CalendarService is also faked so no
Google calls happen.
"""

from datetime import date, datetime
from types import SimpleNamespace

from agent.clinic_config import DEMO_CLINIC
from agent.service import AgentResult, run_conversation
from agent.tools import book_appointment, check_availability, dispatch_tool
from calendar_service.service import SlotUnavailable


# --- Fakes ------------------------------------------------------------------


class FakeCalendar:
    """Stand-in for CalendarService that records calls."""

    def __init__(self, slots=None, booking=None, unavailable=False) -> None:
        self._slots = slots if slots is not None else [datetime.fromisoformat("2026-06-10T09:00:00")]
        self._booking = booking or {
            "id": "evt1",
            "htmlLink": "https://calendar.google.com/evt1",
            "start": "2026-06-10T09:00:00+03:00",
            "end": "2026-06-10T09:30:00+03:00",
        }
        self._unavailable = unavailable
        self.calls: list = []

    def check_availability(self, clinic, start_date, end_date=None, **_):
        self.calls.append(("check", start_date, end_date))
        return self._slots

    def book_appointment(self, clinic, *, name, phone, when, service):
        self.calls.append(("book", name, phone, when, service))
        if self._unavailable:
            raise SlotUnavailable("Този час вече е зает.")
        return self._booking


def _text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _tool_block(block_id: str, name: str, tool_input: dict) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


class _FakeMessages:
    def __init__(self, responses: list) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: list) -> None:
        self.messages = _FakeMessages(responses)


# --- Agent loop -------------------------------------------------------------


def test_run_conversation_runs_tool_loop() -> None:
    responses = [
        SimpleNamespace(
            stop_reason="tool_use",
            content=[_tool_block("t1", "check_availability", {"start_date": "2026-06-10"})],
        ),
        SimpleNamespace(
            stop_reason="end_turn",
            content=[_text_block("Имаме свободен час на 10 юни в 09:00 ч.")],
        ),
    ]
    client = _FakeClient(responses)
    calendar = FakeCalendar()
    history = [{"role": "user", "content": "Искам час за преглед"}]

    result = run_conversation(history, DEMO_CLINIC, client=client, calendar=calendar)

    assert result.reply == "Имаме свободен час на 10 юни в 09:00 ч."
    assert result.bookings == []
    assert len(client.messages.calls) == 2  # initial + after tool result
    assert client.messages.calls[0]["tools"]
    assert "български" in client.messages.calls[0]["system"]
    assert ("check", date(2026, 6, 10), None) in calendar.calls
    second_messages = client.messages.calls[1]["messages"]
    assert any(
        isinstance(m["content"], list)
        and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
        for m in second_messages
    )
    assert history == [{"role": "user", "content": "Искам час за преглед"}]  # not mutated


def test_run_conversation_returns_text_without_tools() -> None:
    responses = [
        SimpleNamespace(stop_reason="end_turn", content=[_text_block("Здравейте! Как мога да помогна?")]),
    ]
    client = _FakeClient(responses)
    result = run_conversation(
        [{"role": "user", "content": "Здрасти"}], DEMO_CLINIC, client=client, calendar=FakeCalendar()
    )
    assert result.reply == "Здравейте! Как мога да помогна?"
    assert len(client.messages.calls) == 1


def test_run_conversation_collects_bookings() -> None:
    booking_input = {
        "name": "Иван Петров",
        "phone": "0888123456",
        "datetime": "2026-06-10T09:00:00",
        "service": "Профилактичен преглед",
        "consent_confirmed": True,
    }
    responses = [
        SimpleNamespace(
            stop_reason="tool_use", content=[_tool_block("b1", "book_appointment", booking_input)]
        ),
        SimpleNamespace(stop_reason="end_turn", content=[_text_block("Записахме Ви часа!")]),
    ]
    result = run_conversation(
        [{"role": "user", "content": "Запиши ме"}],
        DEMO_CLINIC,
        client=_FakeClient(responses),
        calendar=FakeCalendar(),
    )
    assert result.reply == "Записахме Ви часа!"
    assert len(result.bookings) == 1
    assert result.bookings[0]["name"] == "Иван Петров"
    assert result.bookings[0]["event_id"] == "evt1"


# --- Tool wrappers ----------------------------------------------------------


def test_check_availability_tool_formats_slots() -> None:
    slots = [datetime.fromisoformat("2026-06-10T09:00:00"), datetime.fromisoformat("2026-06-10T11:30:00")]
    calendar = FakeCalendar(slots=slots)
    result = check_availability({"start_date": "2026-06-10"}, DEMO_CLINIC, calendar)
    assert result["slots"] == ["2026-06-10T09:00:00", "2026-06-10T11:30:00"]
    assert ("check", date(2026, 6, 10), None) in calendar.calls


def test_check_availability_tool_rejects_bad_date() -> None:
    result = check_availability({"start_date": "not-a-date"}, DEMO_CLINIC, FakeCalendar())
    assert "error" in result


def test_book_appointment_tool_confirms() -> None:
    result = book_appointment(
        {
            "name": "Иван Петров",
            "phone": "0888123456",
            "datetime": "2026-06-10T09:00:00",
            "service": "Профилактичен преглед",
            "consent_confirmed": True,
        },
        DEMO_CLINIC,
        FakeCalendar(),
    )
    assert result["status"] == "confirmed"
    assert result["event_id"] == "evt1"
    assert result["link"].startswith("https://")
    assert result["name"] == "Иван Петров"


def test_book_appointment_tool_reports_missing_fields() -> None:
    result = book_appointment({"name": "Иван"}, DEMO_CLINIC, FakeCalendar())
    assert result["status"] == "error"


def test_book_appointment_tool_requires_consent() -> None:
    # All fields present but consent_confirmed missing -> must be refused.
    result = book_appointment(
        {
            "name": "Иван Петров",
            "phone": "0888123456",
            "datetime": "2026-06-10T09:00:00",
            "service": "Профилактичен преглед",
        },
        DEMO_CLINIC,
        FakeCalendar(),
    )
    assert result["status"] == "error"
    assert "съгласие" in result["error"]


def test_book_appointment_tool_reports_unavailable() -> None:
    result = book_appointment(
        {
            "name": "Иван Петров",
            "phone": "0888123456",
            "datetime": "2026-06-10T09:00:00",
            "service": "Профилактичен преглед",
            "consent_confirmed": True,
        },
        DEMO_CLINIC,
        FakeCalendar(unavailable=True),
    )
    assert result["status"] == "unavailable"
    assert "error" in result


def test_dispatch_unknown_tool_returns_error() -> None:
    result = dispatch_tool("does_not_exist", {}, clinic=DEMO_CLINIC, calendar=FakeCalendar())
    assert "error" in result
