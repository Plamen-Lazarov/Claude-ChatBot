"""Per-clinic configuration.

``ClinicConfig`` is the single shape the agent and calendar code consume. The
database (clinics table) is the source of truth at runtime — see
``db.repository.get_clinic_config`` — while ``DEMO_CLINIC`` here is the in-code
seed used to populate a fresh database (``db.seed``).
"""

from datetime import date, time

from pydantic import BaseModel, Field

# Bulgarian weekday names, Monday-first (matches date.weekday(): 0=Mon..6=Sun).
_BG_DAYS = ["понеделник", "вторник", "сряда", "четвъртък", "петък", "събота", "неделя"]


class ClinicConfig(BaseModel):
    """Everything the agent needs to know about one clinic."""

    id: str
    name: str
    timezone: str = "Europe/Sofia"
    # weekday (0=Mon .. 6=Sun) -> ("HH:MM", "HH:MM") open/close. Missing = closed.
    working_hours: dict[int, tuple[str, str]] = Field(default_factory=dict)
    appointment_length_min: int = 30
    buffer_min: int = 10
    services: list[str] = Field(default_factory=list)
    # Google Calendar id to read free/busy from and write events to. Must be
    # shared with the service-account email (see README).
    google_calendar_id: str = "primary"
    # Public clinic phone shown to patients / used for the emergency fallback.
    phone: str | None = None
    # Where to notify the owner of new bookings (used by the email notifier).
    owner_email: str | None = None
    owner_phone: str | None = None

    def hours_for(self, day: date) -> tuple[time, time] | None:
        """Return (open, close) times for the given date, or None if closed."""
        hm = self.working_hours.get(day.weekday())
        if not hm:
            return None
        open_s, close_s = hm
        return time.fromisoformat(open_s), time.fromisoformat(close_s)

    def working_hours_text(self) -> str:
        """Render working hours as compact Bulgarian text for the prompt.

        Consecutive weekdays with identical hours are grouped, e.g.
        "понеделник–петък 09:00–18:00".
        """
        groups: list[tuple[int, int, tuple[str, str]]] = []
        for wd in range(7):
            hm = self.working_hours.get(wd)
            if hm is None:
                continue
            if groups and groups[-1][2] == hm and groups[-1][1] == wd - 1:
                start, _, hours = groups[-1]
                groups[-1] = (start, wd, hours)
            else:
                groups.append((wd, wd, hm))
        parts = []
        for start, end, (open_s, close_s) in groups:
            days = _BG_DAYS[start] if start == end else f"{_BG_DAYS[start]}–{_BG_DAYS[end]}"
            parts.append(f"{days} {open_s}–{close_s}")
        return ", ".join(parts) if parts else "по уговорка"


# --- Demo clinic, used until the DB lands -----------------------------------

DEMO_CLINIC = ClinicConfig(
    id="demo-clinic",
    name="Дентал Студио Смайл",
    working_hours={
        0: ("09:00", "18:00"),
        1: ("09:00", "18:00"),
        2: ("09:00", "18:00"),
        3: ("09:00", "18:00"),
        4: ("09:00", "18:00"),
    },
    services=[
        "Профилактичен преглед",
        "Почистване на зъбен камък",
        "Пломба",
        "Избелване на зъби",
        "Спешен преглед",
    ],
    # IMPORTANT: for a service account, "primary" is the service account's OWN
    # (empty) calendar. To demo end-to-end, set this to the clinic's real
    # Google Calendar ID and share that calendar with the service-account email.
    google_calendar_id="primary",
    # Set to a real address to receive booking emails (requires SMTP_* in .env).
    owner_email="owner@example.com",
    phone="+359 2 123 4567",
)
