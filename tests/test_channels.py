"""Tests for the web channel."""

from channels.web import WebChannel


def test_web_channel_parse() -> None:
    msg = WebChannel().parse({"clinic_id": "c1", "message": "здрасти", "conversation_id": "x"})
    assert msg.clinic_id == "c1"
    assert msg.text == "здрасти"
    assert msg.conversation_id == "x"


def test_web_channel_parse_without_conversation_id() -> None:
    msg = WebChannel().parse({"clinic_id": "c1", "message": "здрасти"})
    assert msg.conversation_id is None


def test_web_channel_format_reply() -> None:
    assert WebChannel().format_reply("cid", "Здравейте") == {
        "conversation_id": "cid",
        "reply": "Здравейте",
    }
