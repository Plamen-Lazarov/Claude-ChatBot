# ClinicBot — AI Booking Assistant for Dental Clinics

A text-based AI assistant that handles appointment booking for small dental
clinics in Bulgaria. A patient sends a message (web chat widget first), an AI
agent replies **in Bulgarian**, checks the clinic's availability, books the
appointment, and creates an event in the clinic's Google Calendar. The clinic
owner is notified of each booking.

> **Status:** MVP complete — message webhook, Bulgarian Claude agent with tool
> use, Google Calendar booking (incl. patient self-service cancellation and
> rescheduling), embeddable chat widget, SQLite persistence and owner
> notifications, plus rate limiting and GDPR consent / on-demand erasure /
> retention scrub. See the roadmap and security status below.

## Tech stack
- Python 3.11+, FastAPI + Uvicorn
- LLM: Anthropic API (Claude) with tool use
- Calendar: Google Calendar API (OAuth2)
- DB: SQLite via SQLAlchemy (Postgres-ready models)
- Widget: single static HTML/CSS/JS file (no framework)
- Config/secrets: `python-dotenv` / pydantic-settings, all via `.env`

## Project layout
```
api/        FastAPI app and HTTP endpoints (webhook, health)
agent/      Claude agent: system prompt, tool definitions, conversation loop
calendar_service/  Google Calendar integration (free/busy reads, event creation)
channels/   Messaging channels behind a base interface (web widget now)
db/         SQLAlchemy models and session management
config/     Settings loaded from environment variables
tests/      pytest tests, one per service
```

## Getting started

1. Create and activate a virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1   # Windows PowerShell
   # source .venv/bin/activate     # macOS / Linux
   ```

2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```

3. Create your local config from the template and fill in real values:
   ```powershell
   Copy-Item .env.example .env
   ```
   `.env` is gitignored — **never commit secrets.**

4. Run the API:
   ```powershell
   uvicorn api.main:app --reload
   ```

5. Check it's alive: open http://127.0.0.1:8000/health
   (interactive API docs at http://127.0.0.1:8000/docs).

6. Try the chat widget: open http://127.0.0.1:8000/ in a browser. (To actually
   get replies you need a real `ANTHROPIC_API_KEY` in `.env`, and a shared
   Google Calendar for booking — see below.) The DB (`clinicbot.db`) and the
   demo clinic are created automatically on first start.

## Running tests
```powershell
pytest
```

## Database migrations

The schema is versioned with **Alembic** so a real database (incl. a future
Postgres) can be migrated without dropping data. The migration environment reads
`DATABASE_URL` from app settings, so it targets the same DB as the app.

```powershell
alembic upgrade head      # build/upgrade the schema to the latest revision
alembic downgrade -1      # roll back one revision
alembic revision --autogenerate -m "describe change"   # after editing db/models.py
```

In development the app also calls `create_all` on startup for convenience; in
production run `alembic upgrade head` instead.

## Google Calendar setup (service account)

ClinicBot uses a **service account** so no clinic has to do a browser login.
Each clinic just shares its calendar with the service account's email.

**One-time, in Google Cloud Console (you, the operator):**
1. Create a project: console.cloud.google.com → project picker → **New Project**.
2. Enable the API: **APIs & Services → Library** → search "Google Calendar API" → **Enable**.
3. Create the service account: **APIs & Services → Credentials → Create credentials
   → Service account**. Name it (e.g. `clinicbot`), **Create and continue**, skip the
   optional role/grants, **Done**.
4. Make a key: open the service account → **Keys → Add key → Create new key → JSON**.
   A `.json` file downloads. Save it as `service-account.json` in the project root
   (it's gitignored). Set `GOOGLE_SERVICE_ACCOUNT_FILE` in `.env` if you put it elsewhere.

**Per clinic (the clinic owner, or you on their behalf):**
5. In Google Calendar → the clinic's calendar → **Settings and sharing**.
6. Under **Share with specific people**, add the service account's email
   (the `client_email` from the JSON, like `clinicbot@<project>.iam.gserviceaccount.com`)
   with permission **"Make changes to events"**.
7. Under **Integrate calendar**, copy the **Calendar ID** and set it as the clinic's
   `google_calendar_id` (in `agent/clinic_config.py` for now; the DB later).

**Verify it works:**
```powershell
python -m calendar_service.auth
```
This prints the service-account email and tries to read the configured calendar's
free/busy, reporting `[OK]` or `[ERROR]` with a hint.

## Roadmap (MVP)
1. ✅ Project scaffold + `/health`
2. ✅ Message webhook endpoint (`POST /api/messages`)
3. ✅ Claude agent with Bulgarian system prompt + tool use
4. ✅ Agent tools: `check_availability`, `book_appointment`, `cancel_appointment`, `reschedule_appointment`
5. ✅ Google Calendar integration (free/busy + create event)
6. ✅ Embeddable web chat widget (served at `/`)
7. ✅ SQLite models: clinics, conversations, messages, bookings
8. ✅ Per-clinic config (hours, slot length, buffer, services, calendar ID)

### Security & compliance status
- ✅ **Rate limiting** — IP-based (slowapi), `30/hour` per IP on `/api/messages` (configurable via `RATE_LIMIT`).
- ✅ **Double-booking** — DB reservation lock (`slot_reservations`, unique clinic+start, TTL expiry) **plus** a free/busy recheck and working-hours/past validation.
- ✅ **Prompt hardening** — scope-lock, prompt-injection resistance, medical-triage refusal with an emergency phone fallback.
- ✅ **GDPR** — code-enforced consent (`consent_confirmed`) before booking;
  on-demand erasure via `POST /api/conversations/{id}/forget` (exposed as a
  "delete my data" control in the widget; redacts stored PII, cancels the
  linked calendar event and notifies the clinic owner the slot is free);
  scheduled PII scrub via `python -m scripts.scrub_pii`
  (`RETENTION_DAYS`, default 90).

### Still open before production
- **No authentication** on the API (it's rate-limited, but unauthenticated).
- Rate-limit + reservation storage are in-memory / SQLite (single-process); use Redis + Postgres for multi-instance scale.
- No admin UI to manage clinics; config is seeded from code.
- Dev auto-creates tables via `create_all` on startup; production should run `alembic upgrade head` (migrations live in `migrations/`).
