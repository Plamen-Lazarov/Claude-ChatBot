"""The booking agent: drive a Claude conversation with tool use.

``run_conversation`` takes the conversation history and a clinic config, calls
the Anthropic API with the Bulgarian system prompt and the two tools, and runs
the tool-use loop: when Claude asks to use a tool, we execute it (which talks
to Google Calendar via CalendarService), feed the result back, and continue
until Claude returns a normal text reply.

It returns an ``AgentResult`` carrying the reply text plus any bookings made
this turn, so the caller (e.g. the webhook) can persist them. The agent itself
stays storage-agnostic.
"""

import json
from dataclasses import dataclass, field
from datetime import date

from anthropic import Anthropic
from sqlalchemy.orm import Session

from agent.clinic_config import ClinicConfig
from agent.prompts import build_system_prompt
from agent.tools import TOOL_SCHEMAS, dispatch_tool
from calendar_service.service import CalendarService
from config.settings import get_settings

MAX_TOKENS = 1024
_FALLBACK_REPLY = "Извинявам се, възникна затруднение. Моля, опитайте отново или се обадете в клиниката."


@dataclass
class AgentResult:
    """Outcome of one assistant turn."""

    reply: str
    bookings: list[dict] = field(default_factory=list)
    cancellations: list[dict] = field(default_factory=list)
    reschedules: list[dict] = field(default_factory=list)


def _content_to_dicts(content: list) -> list[dict]:
    """Convert response content blocks to plain dicts for the next request.

    Works for both real SDK blocks and test doubles since we only read
    attributes. Block types we don't handle (e.g. thinking) are skipped.
    """
    blocks: list[dict] = []
    for block in content:
        if block.type == "text":
            blocks.append({"type": "text", "text": block.text})
        elif block.type == "tool_use":
            blocks.append(
                {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
            )
    return blocks


def _extract_text(content: list) -> str:
    """Join all text blocks from a response into one string."""
    return "".join(b.text for b in content if b.type == "text").strip()


def run_conversation(
    history: list[dict],
    clinic: ClinicConfig,
    *,
    client: Anthropic | None = None,
    calendar: CalendarService | None = None,
    db: Session | None = None,
    max_tool_iterations: int = 5,
) -> AgentResult:
    """Run one assistant turn over the given history.

    Args:
        history: prior messages as ``{"role", "content"}`` dicts. The last is
            normally the patient's new message. Not mutated.
        clinic: the clinic whose prompt/services/hours/calendar to use.
        client: an Anthropic client; if None one is built from settings.
        calendar: a CalendarService; built lazily on first tool use if None, so
            plain chit-chat turns don't require Google credentials.
        max_tool_iterations: cap on tool-use round trips to avoid loops.

    Returns:
        An AgentResult with the Bulgarian reply and any bookings made.
    """
    settings = get_settings()
    client = client or Anthropic(api_key=settings.anthropic_api_key)
    system = build_system_prompt(clinic, date.today())

    # Copy so tool-use blocks we append don't leak into the caller's history.
    messages: list[dict] = list(history)
    bookings: list[dict] = []
    cancellations: list[dict] = []
    reschedules: list[dict] = []

    for _ in range(max_tool_iterations):
        response = client.messages.create(
            model=settings.anthropic_model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=TOOL_SCHEMAS,
            messages=messages,
        )

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        # No tool requested (or none parseable) -> this is the final answer.
        if response.stop_reason != "tool_use" or not tool_uses:
            return AgentResult(
                _extract_text(response.content) or _FALLBACK_REPLY,
                bookings,
                cancellations,
                reschedules,
            )

        # Build the calendar client only now that a tool actually needs it.
        if calendar is None:
            calendar = CalendarService()

        # Record the assistant's tool request, then run each tool and feed the
        # results back as a user turn.
        messages.append({"role": "assistant", "content": _content_to_dicts(response.content)})
        tool_results: list[dict] = []
        for block in tool_uses:
            result = dispatch_tool(block.name, block.input, clinic=clinic, calendar=calendar, db=db)
            if block.name == "book_appointment" and result.get("status") == "confirmed":
                bookings.append(result)
            elif block.name == "cancel_appointment" and result.get("status") == "cancelled":
                cancellations.append(result)
            elif block.name == "reschedule_appointment" and result.get("status") == "rescheduled":
                reschedules.append(result)
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result, ensure_ascii=False, default=str),
                }
            )
        messages.append({"role": "user", "content": tool_results})

    # Exhausted the tool-use budget without a final text answer.
    return AgentResult(_FALLBACK_REPLY, bookings, cancellations, reschedules)
