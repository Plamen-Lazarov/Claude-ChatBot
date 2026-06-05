"""Agent tools: schemas advertised to Claude + implementations.

The tool functions are thin wrappers that call ``CalendarService``. They take
the clinic config and a calendar service alongside Claude's tool input, and
return JSON-serialisable dicts that get fed back to the model. Errors are
returned as ``{"error": ...}`` (or ``{"status": "error", ...}``) and logged, so
the agent can recover and reply politely instead of crashing.
"""

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from agent.clinic_config import ClinicConfig
from calendar_service.service import CalendarService, SlotUnavailable
from db import repository

logger = logging.getLogger(__name__)

# --- Tool schemas (advertised to the Anthropic API) -------------------------

TOOL_SCHEMAS: list[dict] = [
    {
        "name": "check_availability",
        "description": (
            "Check the clinic's open appointment slots between two dates. Always "
            "call this before proposing any times; never invent availability. Use "
            "the current date from the system prompt to resolve relative phrases "
            "like 'next week' into real dates."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {
                    "type": "string",
                    "description": "First date to check, ISO format YYYY-MM-DD.",
                },
                "end_date": {
                    "type": "string",
                    "description": "Last date to check, ISO YYYY-MM-DD. Omit to check just start_date.",
                },
                "service": {
                    "type": "string",
                    "description": "Optional service the patient wants.",
                },
            },
            "required": ["start_date"],
        },
    },
    {
        "name": "book_appointment",
        "description": (
            "Book an appointment for the patient. Only call this after the patient "
            "has confirmed their name, phone, service and the exact time."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Patient's full name."},
                "phone": {"type": "string", "description": "Patient's phone number."},
                "datetime": {
                    "type": "string",
                    "description": "Appointment start in ISO 8601 local time, e.g. 2026-06-10T09:00:00.",
                },
                "service": {"type": "string", "description": "The service to book."},
                "consent_confirmed": {
                    "type": "boolean",
                    "description": "True ONLY after the patient explicitly consents to storing their personal data (name, phone) for the booking.",
                },
            },
            "required": ["name", "phone", "datetime", "service", "consent_confirmed"],
        },
    },
]


# --- Implementations --------------------------------------------------------


def check_availability(
    tool_input: dict, clinic: ClinicConfig, calendar: CalendarService, db=None
) -> dict:
    """Read open slots from the clinic's calendar and return them as ISO strings."""
    try:
        start = date.fromisoformat(tool_input["start_date"])
    except (KeyError, ValueError) as exc:
        return {"error": f"Невалидна начална дата: {exc}"}

    end = None
    if tool_input.get("end_date"):
        try:
            end = date.fromisoformat(tool_input["end_date"])
        except ValueError as exc:
            return {"error": f"Невалидна крайна дата: {exc}"}

    # Treat in-flight DB reservations as busy so two patients can't be offered
    # (and confirm) the same slot concurrently.
    extra_busy = None
    if db is not None:
        repository.cleanup_expired_reservations(db)
        extra_busy = repository.active_reservation_intervals(db, clinic.id)

    try:
        slots = calendar.check_availability(clinic, start, end, extra_busy=extra_busy)
    except Exception as exc:  # noqa: BLE001 - keep the bot resilient to API errors
        logger.exception("check_availability failed for clinic %s", clinic.id)
        return {"error": f"Грешка при проверка на наличност: {exc}"}

    return {
        "timezone": clinic.timezone,
        "slots": [s.isoformat() for s in slots],
        "note": (
            "Свободни часове от календара на клиниката."
            if slots
            else "Няма свободни часове в този период."
        ),
    }


def book_appointment(
    tool_input: dict, clinic: ClinicConfig, calendar: CalendarService, db=None
) -> dict:
    """Create the calendar event and return a confirmation."""
    required = ("name", "phone", "datetime", "service")
    missing = [field_name for field_name in required if not tool_input.get(field_name)]
    if missing:
        return {"status": "error", "error": f"Липсват данни: {', '.join(missing)}"}

    if not tool_input.get("consent_confirmed"):
        return {
            "status": "error",
            "error": "Изисква се изрично съгласие за обработка на личните данни преди записване.",
        }

    try:
        when = datetime.fromisoformat(tool_input["datetime"])
    except ValueError as exc:
        return {"status": "error", "error": f"Невалидна дата/час: {exc}"}

    # Acquire a short DB reservation lock to close the TOCTOU double-booking race
    # (Google Calendar has no atomic lock). The unique (clinic, start) constraint
    # means only one concurrent request can hold the slot.
    tz = ZoneInfo(clinic.timezone)
    start_dt = when if when.tzinfo else when.replace(tzinfo=tz)
    end_dt = start_dt + timedelta(minutes=clinic.appointment_length_min)
    start_iso = start_dt.isoformat()
    if db is not None and not repository.reserve_slot(db, clinic.id, start_iso, end_dt.isoformat()):
        return {
            "status": "unavailable",
            "error": "Този час току-що беше зает. Моля, изберете друг свободен час.",
        }

    try:
        result = calendar.book_appointment(
            clinic,
            name=tool_input["name"],
            phone=tool_input["phone"],
            when=when,
            service=tool_input["service"],
        )
    except SlotUnavailable as exc:
        # Expected: the slot is taken/past/off-hours. Release the hold, offer another.
        if db is not None:
            repository.release_reservation(db, clinic.id, start_iso)
        return {"status": "unavailable", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - keep the bot resilient to API errors
        if db is not None:
            repository.release_reservation(db, clinic.id, start_iso)
        logger.exception("book_appointment failed for clinic %s", clinic.id)
        return {"status": "error", "error": f"Грешка при запис: {exc}"}

    return {
        "status": "confirmed",
        "event_id": result.get("id"),
        "link": result.get("htmlLink"),
        "start": result.get("start"),
        "service": tool_input["service"],
        "name": tool_input["name"],
        "phone": tool_input["phone"],
        "consent_confirmed": True,
    }


# --- Dispatch ---------------------------------------------------------------

TOOL_FUNCTIONS = {
    "check_availability": check_availability,
    "book_appointment": book_appointment,
}


def dispatch_tool(
    name: str, tool_input: dict, *, clinic: ClinicConfig, calendar: CalendarService, db=None
) -> dict:
    """Run the named tool and return its result dict.

    Unknown tool names return an error dict rather than raising, so the agent
    loop can feed the result back to Claude and recover gracefully.
    """
    fn = TOOL_FUNCTIONS.get(name)
    if fn is None:
        return {"error": f"Unknown tool: {name}"}
    return fn(tool_input, clinic, calendar, db)
