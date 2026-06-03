# Project: AI Booking Assistant for Dental Clinics (working name: ClinicBot)

## What we're building
A text-based AI assistant that handles appointment booking for small dental
clinics in Bulgaria. A patient sends a message (web chat widget first; Viber/
WhatsApp later), an AI agent replies IN BULGARIAN, checks the clinic's
availability, books the appointment, and creates an event in the clinic's
Google Calendar. The clinic owner is notified of each booking. Sold as a
monthly subscription per clinic.

## Why
Clinics lose revenue from missed calls and slow replies. This captures bookings
24/7 without a receptionist.

## MVP scope — build ONLY this, in this order
1. FastAPI backend with a webhook endpoint that takes an incoming message and
   returns the AI's reply.
2. An AI agent (Anthropic API, Claude) that runs a booking conversation in
   Bulgarian using tool/function calling.
3. Agent tools: check_availability(date_range) and
   book_appointment(name, phone, datetime, service).
4. Google Calendar integration: read free/busy to find open slots; create an
   event to book.
5. A single-file embeddable web chat widget (plain HTML/CSS/JS) to demo with
   real clinics.
6. SQLite database storing: clinics, conversations, messages, bookings.
7. Per-clinic config: working hours, appointment length, buffer time, list of
   services, Google Calendar ID.

## OUT of scope for now — do NOT build these yet
- Voice/phone calls.
- Viber/WhatsApp/Instagram. (Design the messaging layer behind an interface so a
  new channel can be added later, but only IMPLEMENT the web widget now.)
- Billing, languages other than Bulgarian, an admin dashboard, clinic login/auth.

## Tech stack
- Python 3.11+, FastAPI + Uvicorn.
- LLM: Anthropic API (claude) with tool use.
- Calendar: Google Calendar API (google-api-python-client, OAuth2).
- DB: SQLite via SQLAlchemy (design models so we can migrate to Postgres later).
- Widget: one static HTML/CSS/JS file, no framework.
- Config/secrets: python-dotenv. ALL secrets live in a .env file that is
  gitignored. NEVER hardcode keys or put them in this file.

## Architecture
incoming message -> FastAPI webhook -> ConversationService loads history +
clinic config -> calls Claude with a Bulgarian system prompt + tools -> agent
calls check_availability / book_appointment -> CalendarService talks to Google
Calendar -> reply returned; booking saved to DB; owner notified.
Keep the messaging channel behind a base Channel class so the web widget today
and Viber/WhatsApp later are just implementations.

## Conventions
- Type hints everywhere; docstrings on public functions.
- Small, single-purpose modules: api/, agent/, calendar/, channels/, db/, config/.
- A pytest test for each service as it's added.
- All config via environment variables; provide a .env.example.

## How to work with me
- I'm a full-stack dev but new to AI agents and to this codebase. After each
  step, briefly explain what you built, why, and what each file does, so I learn.
- Work in small, reviewable increments — one feature at a time, not the whole app.
- Before coding a new part, propose a short plan and wait for my OK.
- When a decision needs info you don't have, ASK me instead of guessing silently.