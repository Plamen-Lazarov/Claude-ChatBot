"""End-to-end smoke test: REAL Claude + REAL Google Calendar.

This makes a real (paid) Anthropic call and reads/writes a real Google Calendar.
It is not part of the pytest suite.

Prerequisites:
  * .env with a valid ANTHROPIC_API_KEY
  * service-account.json present (GOOGLE_SERVICE_ACCOUNT_FILE)
  * the target calendar shared with the service-account email ('Make changes to events')

Usage:
  python -m scripts.e2e_smoke <calendar_id>
  (omit <calendar_id> to use the demo clinic's configured google_calendar_id)
"""

import sys
from datetime import date, timedelta

from agent.clinic_config import DEMO_CLINIC
from agent.service import run_conversation
from calendar_service.service import CalendarService
from config.settings import configure_logging, get_settings


def main() -> int:
    configure_logging()
    settings = get_settings()

    if not settings.anthropic_api_key:
        print("[ERROR] ANTHROPIC_API_KEY is not set in .env.")
        return 1

    calendar_id = sys.argv[1] if len(sys.argv) > 1 else DEMO_CLINIC.google_calendar_id
    if calendar_id == "primary":
        print("[WARN] Using 'primary' (the service account's own calendar).")
        print("       Pass your real shared calendar id: python -m scripts.e2e_smoke <calendar_id>")

    clinic = DEMO_CLINIC.model_copy(update={"google_calendar_id": calendar_id})

    try:
        calendar = CalendarService()  # real client from service-account.json
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Could not build calendar client: {exc}")
        return 1

    # --- 1) Read availability directly (tests the service-account + sharing) ---
    start = date.today() + timedelta(days=2)
    end = start + timedelta(days=5)
    print(f"\n=== 1. check_availability {start} .. {end} on '{calendar_id}' ===")
    try:
        slots = calendar.check_availability(clinic, start, end)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] check_availability failed: {exc}")
        print("        Is the calendar shared with the service-account email?")
        return 1
    print("Open slots:", [s.isoformat() for s in slots[:5]] or "(none)")

    # --- 2) Drive a booking conversation through the REAL agent ---------------
    print("\n=== 2. Booking conversation (real Claude) ===")
    history: list[dict] = []
    turns = [
        f"Здравейте! Искам да запиша профилактичен преглед някъде след {start.isoformat()}.",
        "Запишете ме за първия свободен час. Казвам се Иван Тестов, телефон 0888123456. "
        "Съгласен съм да съхраните личните ми данни за резервацията.",
    ]
    result = None
    for turn in turns:
        history.append({"role": "user", "content": turn})
        print(f"\n[Пациент] {turn}")
        result = run_conversation(history, clinic, calendar=calendar)
        history.append({"role": "assistant", "content": result.reply})
        print(f"[Асистент] {result.reply}")

    # --- 3) Report any booking made ------------------------------------------
    print("\n=== 3. Result ===")
    if result and result.bookings:
        for booking in result.bookings:
            print(f"[OK] Booked: {booking.get('start')} — {booking.get('service')}")
            print(f"     Event: {booking.get('link')}")
        print("Note: this created a REAL calendar event — delete it from the calendar if unwanted.")
    else:
        print("No booking was created in these turns (the assistant may have asked to confirm).")
        print("That's fine — Claude + calendar availability still ran end to end.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
