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
    {
        "name": "cancel_appointment",
        "description": (
            "Cancel a patient's existing appointment. Look the booking up by the "
            "phone number it was made with. If several upcoming appointments share "
            "that number, ask the patient which one and pass its exact datetime. "
            "Always confirm the service and time with the patient before calling this."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "phone": {
                    "type": "string",
                    "description": "Phone number the appointment was booked with.",
                },
                "datetime": {
                    "type": "string",
                    "description": (
                        "Optional appointment start in ISO 8601 local time, used to pick "
                        "one when several upcoming appointments share the phone number."
                    ),
                },
            },
            "required": ["phone"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": (
            "Move a patient's existing appointment to a new time. Look the booking "
            "up by the phone number it was made with. If several upcoming "
            "appointments share that number, ask the patient which one and pass its "
            "current start in 'current_datetime'. ALWAYS use check_availability "
            "first and confirm the new time with the patient before calling this."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "phone": {
                    "type": "string",
                    "description": "Phone number the appointment was booked with.",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "New appointment start in ISO 8601 local time, e.g. 2026-06-12T14:00:00.",
                },
                "current_datetime": {
                    "type": "string",
                    "description": (
                        "Optional current start of the appointment to move, ISO 8601 local "
                        "time, used to pick one when several upcoming appointments share the phone."
                    ),
                },
            },
            "required": ["phone", "new_datetime"],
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


def _matches_instant(stored_iso: str, wanted: datetime, tz_name: str) -> bool:
    """True if a stored ISO start_time refers to the same instant as ``wanted``."""
    tz = ZoneInfo(tz_name)
    try:
        stored = datetime.fromisoformat(stored_iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return False
    stored = stored if stored.tzinfo else stored.replace(tzinfo=tz)
    wanted = wanted if wanted.tzinfo else wanted.replace(tzinfo=tz)
    return stored == wanted


def cancel_appointment(
    tool_input: dict, clinic: ClinicConfig, calendar: CalendarService, db=None
) -> dict:
    """Find the patient's upcoming appointment by phone and cancel it.

    Returns ``not_found`` when nothing matches, ``multiple`` (with the candidate
    appointments) when the phone has several upcoming bookings and no datetime was
    given to disambiguate, or ``cancelled`` after removing the calendar event. The
    DB row is marked cancelled by the conversation layer (mirroring booking).
    """
    phone = (tool_input.get("phone") or "").strip()
    if not phone:
        return {"status": "error", "error": "Липсва телефонен номер за намиране на резервацията."}
    if db is None:
        return {"status": "error", "error": "Вътрешна грешка: липсва достъп до базата данни."}

    bookings = repository.find_active_bookings(db, clinic.id, phone)
    if not bookings:
        return {"status": "not_found", "error": "Не открих предстоящ запазен час за този телефон."}

    if tool_input.get("datetime"):
        try:
            wanted = datetime.fromisoformat(tool_input["datetime"])
        except ValueError as exc:
            return {"status": "error", "error": f"Невалидна дата/час: {exc}"}
        bookings = [b for b in bookings if _matches_instant(b.start_time, wanted, clinic.timezone)]
        if not bookings:
            return {"status": "not_found", "error": "Не открих час в посочения момент за този телефон."}

    if len(bookings) > 1:
        return {
            "status": "multiple",
            "appointments": [{"datetime": b.start_time, "service": b.service} for b in bookings],
            "note": "Има няколко предстоящи часа за този телефон. Помолете пациента да уточни кой да се отмени.",
        }

    booking = bookings[0]
    if booking.calendar_event_id:
        try:
            calendar.cancel_event(clinic, booking.calendar_event_id)
        except Exception as exc:  # noqa: BLE001 - keep the bot resilient to API errors
            logger.exception("cancel_event failed for booking %s", booking.id)
            return {"status": "error", "error": f"Грешка при анулиране в календара: {exc}"}

    return {
        "status": "cancelled",
        "booking_id": booking.id,
        "service": booking.service,
        "start": booking.start_time,
        "phone": booking.phone,
    }


def reschedule_appointment(
    tool_input: dict, clinic: ClinicConfig, calendar: CalendarService, db=None
) -> dict:
    """Find the patient's upcoming appointment by phone and move it to a new time.

    Returns ``not_found`` when nothing matches, ``multiple`` (with the candidate
    appointments) when the phone has several upcoming bookings and no
    ``current_datetime`` was given to disambiguate, ``unavailable`` when the new
    slot is taken/past/off-hours, or ``rescheduled`` after moving the calendar
    event. The DB row's time is updated by the conversation layer (mirroring
    booking/cancel).
    """
    phone = (tool_input.get("phone") or "").strip()
    if not phone:
        return {"status": "error", "error": "Липсва телефонен номер за намиране на резервацията."}
    if db is None:
        return {"status": "error", "error": "Вътрешна грешка: липсва достъп до базата данни."}

    try:
        new_when = datetime.fromisoformat(tool_input["new_datetime"])
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": f"Невалидна нова дата/час: {exc}"}

    bookings = repository.find_active_bookings(db, clinic.id, phone)
    if not bookings:
        return {"status": "not_found", "error": "Не открих предстоящ запазен час за този телефон."}

    if tool_input.get("current_datetime"):
        try:
            wanted = datetime.fromisoformat(tool_input["current_datetime"])
        except ValueError as exc:
            return {"status": "error", "error": f"Невалидна дата/час: {exc}"}
        bookings = [b for b in bookings if _matches_instant(b.start_time, wanted, clinic.timezone)]
        if not bookings:
            return {"status": "not_found", "error": "Не открих час в посочения момент за този телефон."}

    if len(bookings) > 1:
        return {
            "status": "multiple",
            "appointments": [{"datetime": b.start_time, "service": b.service} for b in bookings],
            "note": "Има няколко предстоящи часа за този телефон. Помолете пациента да уточни кой да се пренасрочи.",
        }

    booking = bookings[0]

    # Hold the NEW slot so a concurrent booking/reschedule can't grab it between
    # our free/busy check and the calendar move (same lock book_appointment uses).
    tz = ZoneInfo(clinic.timezone)
    new_start = new_when if new_when.tzinfo else new_when.replace(tzinfo=tz)
    new_end = new_start + timedelta(minutes=clinic.appointment_length_min)
    new_start_iso = new_start.isoformat()
    if not repository.reserve_slot(db, clinic.id, new_start_iso, new_end.isoformat()):
        return {
            "status": "unavailable",
            "error": "Този час току-що беше зает. Моля, изберете друг свободен час.",
        }

    # Pass the current start so the calendar layer ignores this event's own slot
    # when checking the new time is free (lets a patient shift onto themselves).
    try:
        old_parsed = datetime.fromisoformat(booking.start_time.replace("Z", "+00:00"))
        old_start = old_parsed if old_parsed.tzinfo else old_parsed.replace(tzinfo=tz)
    except (ValueError, AttributeError):
        old_start = None

    link = booking.calendar_link
    if booking.calendar_event_id:
        try:
            result = calendar.reschedule_event(
                clinic, booking.calendar_event_id, when=new_when, old_start=old_start
            )
            link = result.get("htmlLink") or link
        except SlotUnavailable as exc:
            repository.release_reservation(db, clinic.id, new_start_iso)
            return {"status": "unavailable", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - keep the bot resilient to API errors
            repository.release_reservation(db, clinic.id, new_start_iso)
            logger.exception("reschedule_event failed for booking %s", booking.id)
            return {"status": "error", "error": f"Грешка при пренасрочване: {exc}"}

    return {
        "status": "rescheduled",
        "booking_id": booking.id,
        "service": booking.service,
        "name": booking.patient_name,
        "phone": booking.phone,
        "old_start": booking.start_time,
        "start": new_start_iso,
        "event_id": booking.calendar_event_id,
        "link": link,
    }


# --- Dispatch ---------------------------------------------------------------

TOOL_FUNCTIONS = {
    "check_availability": check_availability,
    "book_appointment": book_appointment,
    "cancel_appointment": cancel_appointment,
    "reschedule_appointment": reschedule_appointment,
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
