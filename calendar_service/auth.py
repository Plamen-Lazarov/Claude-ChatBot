"""Build an authenticated Google Calendar API client from a service-account key.

We use a service account (no per-user browser consent). Each clinic shares its
Google Calendar with the service account's email; this module then reads
free/busy and creates events on that calendar.

Run a one-time connectivity check with:
    python -m calendar_service.auth
"""

import json
from functools import lru_cache

from google.oauth2 import service_account
from googleapiclient.discovery import Resource, build

from config.settings import get_settings

# Full calendar scope: read free/busy AND create events.
SCOPES = ["https://www.googleapis.com/auth/calendar"]


def build_calendar_client() -> Resource:
    """Create a Google Calendar API client from the service-account key file."""
    settings = get_settings()
    creds = service_account.Credentials.from_service_account_file(
        settings.google_service_account_file, scopes=SCOPES
    )
    # cache_discovery=False avoids a noisy warning and an on-disk cache.
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


@lru_cache
def get_calendar_client() -> Resource:
    """Return a cached singleton Google Calendar client."""
    return build_calendar_client()


def _service_account_email(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh).get("client_email", "<unknown>")


def _check() -> None:
    """Print the service-account email and try to read the demo calendar.

    A quick way to confirm the key works and the calendar is shared correctly.
    """
    from datetime import datetime, timedelta, timezone

    from agent.clinic_config import DEMO_CLINIC

    settings = get_settings()
    print(f"Service-account key file: {settings.google_service_account_file}")
    try:
        email = _service_account_email(settings.google_service_account_file)
    except FileNotFoundError:
        print("  [ERROR] Key file not found. Set GOOGLE_SERVICE_ACCOUNT_FILE in .env.")
        return
    print(f"Service-account email:    {email}")
    print("  -> Share each clinic's Google Calendar with this address ('Make changes to events').")

    cal_id = DEMO_CLINIC.google_calendar_id
    now = datetime.now(timezone.utc)
    body = {
        "timeMin": now.isoformat(),
        "timeMax": (now + timedelta(days=1)).isoformat(),
        "items": [{"id": cal_id}],
    }
    try:
        resp = build_calendar_client().freebusy().query(body=body).execute()
        cal = resp["calendars"][cal_id]
        if cal.get("errors"):
            print(f"  [ERROR] Cannot read calendar '{cal_id}': {cal['errors']}")
            print("    Check the calendar id and that it is shared with the service account.")
        else:
            busy = cal.get("busy", [])
            print(f"  [OK] Read free/busy for '{cal_id}' ({len(busy)} busy block(s) in next 24h).")
    except Exception as exc:  # noqa: BLE001 - surface any setup error to the user
        print(f"  [ERROR] API error: {exc}")


if __name__ == "__main__":
    _check()
