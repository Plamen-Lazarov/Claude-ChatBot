"""Messaging channel interface.

The web widget is the only channel implemented now, but Viber/WhatsApp/etc.
will arrive later. Each channel knows how to turn its own raw payload into a
neutral ``IncomingMessage`` and how to format a reply back. Everything between
(ConversationService -> agent -> calendar) is channel-agnostic.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class IncomingMessage:
    """A message normalised across channels."""

    clinic_id: str
    text: str
    conversation_id: str | None = None
    sender: str | None = None  # phone / handle, for future channels


class Channel(ABC):
    """Base class every messaging channel implements."""

    name: str

    @abstractmethod
    def parse(self, payload: dict) -> IncomingMessage:
        """Convert a raw inbound payload into an IncomingMessage."""

    @abstractmethod
    def format_reply(self, conversation_id: str, reply: str) -> dict:
        """Format the assistant's reply into this channel's response shape."""
