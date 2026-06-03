"""Web chat widget channel.

The browser widget POSTs JSON to /api/messages, so parsing/formatting are
near-trivial here. The value is the seam: other channels implement the same
interface without the rest of the app changing.
"""

from channels.base import Channel, IncomingMessage


class WebChannel(Channel):
    name = "web"

    def parse(self, payload: dict) -> IncomingMessage:
        return IncomingMessage(
            clinic_id=payload["clinic_id"],
            text=payload["message"],
            conversation_id=payload.get("conversation_id"),
        )

    def format_reply(self, conversation_id: str, reply: str) -> dict:
        return {"conversation_id": conversation_id, "reply": reply}
