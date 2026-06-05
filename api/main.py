"""FastAPI application entry point.

Exposes:
- GET  /             the embeddable chat widget (demo)
- GET  /health       liveness probe
- POST /api/messages send a patient message, get the AI's Bulgarian reply

Conversations, messages and bookings are persisted to the database. The clinic
is loaded from the DB; messages flow through a Channel (web) and the
ConversationService, keeping the endpoint thin and channel-agnostic.

Run locally with:
    uvicorn api.main:app --reload
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agent.conversation import ConversationService
from calendar_service.service import CalendarService
from channels.web import WebChannel
from config.settings import configure_logging, get_settings
from db import repository
from db.seed import seed_demo_clinic
from db.session import SessionLocal, get_db, init_db
from notifications.factory import get_notifier

logger = logging.getLogger(__name__)

_WIDGET_FILE = Path(__file__).resolve().parent.parent / "channels" / "widget.html"
_web_channel = WebChannel()

# IP-based rate limiting to protect Anthropic credits from spam/scraping.
# In-memory storage = per-process (fine for MVP; use Redis storage_uri to scale).
limiter = Limiter(key_func=get_remote_address)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create tables and seed the demo clinic on startup."""
    configure_logging()
    init_db()
    with SessionLocal() as db:
        seed_demo_clinic(db)
    yield


app = FastAPI(
    title="ClinicBot",
    description="AI booking assistant for dental clinics.",
    version="0.1.0",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# The widget is embeddable on clinic sites (other origins). No cookies/auth are
# used, so a permissive origin policy is acceptable for now; restrict to known
# clinic domains before production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["*"],
)


class MessageRequest(BaseModel):
    """An incoming patient message."""

    clinic_id: str = Field(..., description="Which clinic this conversation belongs to.")
    message: str = Field(
        ..., min_length=1, max_length=2000, description="The patient's message text."
    )
    conversation_id: str | None = Field(
        None, description="Omit to start a new conversation; pass back to continue one."
    )


class MessageResponse(BaseModel):
    """The assistant's reply plus the conversation id to continue with."""

    conversation_id: str
    reply: str


class ForgetResponse(BaseModel):
    """Result of a GDPR erasure request for one conversation."""

    conversation_id: str
    messages_redacted: int
    bookings_redacted: int
    appointments_cancelled: int
    detail: str


@app.get("/", include_in_schema=False)
def widget() -> FileResponse:
    """Serve the demo chat widget."""
    return FileResponse(_WIDGET_FILE)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    """Liveness probe. Returns the current app environment."""
    return {"status": "ok", "env": get_settings().app_env}


@app.post("/api/messages", response_model=MessageResponse, tags=["chat"])
@limiter.limit(get_settings().rate_limit)
def post_message(request: Request, req: MessageRequest, db: Session = Depends(get_db)) -> dict:
    """Handle a patient message and return the AI's reply."""
    clinic = repository.get_clinic_config(db, req.clinic_id)
    if clinic is None:
        raise HTTPException(status_code=404, detail=f"Unknown clinic_id: {req.clinic_id}")

    incoming = _web_channel.parse(req.model_dump())
    conversation_id, reply = ConversationService(db).handle(
        clinic, incoming.conversation_id, incoming.text
    )
    return _web_channel.format_reply(conversation_id, reply)


@app.post(
    "/api/conversations/{conversation_id}/forget",
    response_model=ForgetResponse,
    tags=["chat"],
)
@limiter.limit(get_settings().rate_limit)
def forget_conversation_data(
    request: Request, conversation_id: str, db: Session = Depends(get_db)
) -> dict:
    """Erase a patient's personal data for a conversation (GDPR right to erasure).

    Redacts the stored messages and booking PII, then best-effort cancels any
    linked Google Calendar event so the patient's name/phone don't linger there.
    Calendar failures (e.g. no credentials in the demo) never fail the request —
    the database erasure, which is the legal obligation, has already committed.
    """
    summary = repository.forget_conversation(db, conversation_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Непознат разговор.")

    cancelled = summary["cancelled"]
    appointments_cancelled = 0
    if cancelled:
        clinic = repository.get_clinic_config(db, summary["clinic_id"])
        notifier = get_notifier()
        # Build the calendar client once; if creds are missing the DB erasure
        # (the legal obligation) still stands and we just skip calendar deletes.
        calendar = None
        try:
            calendar = CalendarService()
        except Exception:  # noqa: BLE001 - no calendar creds / API down
            logger.exception("Calendar unavailable during erasure for conversation %s", conversation_id)

        for appt in cancelled:
            event_id = appt.get("event_id")
            if calendar and event_id:
                try:
                    calendar.cancel_event(clinic, event_id)
                    appointments_cancelled += 1
                except Exception:  # noqa: BLE001 - one failed delete must not abort erasure
                    logger.exception("Could not cancel calendar event %s during erasure", event_id)
            # Tell the owner the slot is free again (best-effort, never raises here).
            try:
                notifier.notify_cancellation(clinic, appt)
            except Exception:  # noqa: BLE001 - notification must never break erasure
                logger.exception("Owner cancellation notice failed for clinic %s", summary["clinic_id"])

    detail = "Данните Ви бяха изтрити."
    if appointments_cancelled:
        detail += " Предстоящи часове бяха анулирани."
    return {
        "conversation_id": conversation_id,
        "messages_redacted": summary["messages_redacted"],
        "bookings_redacted": summary["bookings_redacted"],
        "appointments_cancelled": appointments_cancelled,
        "detail": detail,
    }
