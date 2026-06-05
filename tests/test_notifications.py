"""Tests for the owner-notification layer."""

from agent.clinic_config import ClinicConfig
from notifications.base import Notifier
from notifications.email import EmailNotifier
from notifications.log import LogNotifier

_BOOKING = {
    "name": "Иван Петров",
    "phone": "0888123456",
    "service": "Преглед",
    "start": "2026-06-10T09:00:00+03:00",
    "event_id": "evt1",
    "link": "https://calendar.google.com/evt1",
}


def _clinic(**overrides) -> ClinicConfig:
    base = dict(id="c1", name="Test Clinic", owner_email="owner@example.com")
    base.update(overrides)
    return ClinicConfig(**base)


_CANCELLATION = {"service": "Преглед", "start": "2026-07-10T09:00:00+03:00", "event_id": "evt1"}


class _SpyNotifier(Notifier):
    def __init__(self) -> None:
        self.calls: list = []
        self.cancellations: list = []

    def notify_booking(self, clinic, booking) -> None:
        self.calls.append((clinic.id, booking))

    def notify_cancellation(self, clinic, cancellation) -> None:
        self.cancellations.append((clinic.id, cancellation))


class _FakeSMTP:
    """Records messages instead of sending; supports the context-manager API."""

    sent: list = []

    def __init__(self, host, port) -> None:
        self.host, self.port = host, port
        self.tls = False
        self.logged_in = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.tls = True

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, msg):
        _FakeSMTP.sent.append(msg)


def test_log_notifier_does_not_raise(caplog) -> None:
    with caplog.at_level("INFO"):
        LogNotifier().notify_booking(_clinic(), _BOOKING)
    assert "Иван Петров" in caplog.text


def test_email_notifier_sends(monkeypatch) -> None:
    _FakeSMTP.sent = []
    monkeypatch.setattr("notifications.email.smtplib.SMTP", _FakeSMTP)
    notifier = EmailNotifier(host="smtp.example.com", user="u", password="p", sender="bot@example.com")

    notifier.notify_booking(_clinic(), _BOOKING)

    assert len(_FakeSMTP.sent) == 1
    msg = _FakeSMTP.sent[0]
    assert msg["To"] == "owner@example.com"
    assert "Нова резервация" in msg["Subject"]
    assert "Иван Петров" in msg.get_content()


def test_email_notifier_falls_back_without_smtp_host(monkeypatch) -> None:
    # No host configured -> should use the fallback notifier, never touch SMTP.
    monkeypatch.setattr(
        "notifications.email.smtplib.SMTP",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("SMTP should not be used")),
    )
    spy = _SpyNotifier()
    EmailNotifier(host="", fallback=spy).notify_booking(_clinic(), _BOOKING)
    assert len(spy.calls) == 1


def test_email_notifier_falls_back_without_owner_email() -> None:
    spy = _SpyNotifier()
    notifier = EmailNotifier(host="smtp.example.com", fallback=spy)
    notifier.notify_booking(_clinic(owner_email=None), _BOOKING)
    assert len(spy.calls) == 1


def test_log_notifier_cancellation_does_not_raise(caplog) -> None:
    with caplog.at_level("INFO"):
        LogNotifier().notify_cancellation(_clinic(), _CANCELLATION)
    assert "Преглед" in caplog.text


def test_email_notifier_sends_cancellation(monkeypatch) -> None:
    _FakeSMTP.sent = []
    monkeypatch.setattr("notifications.email.smtplib.SMTP", _FakeSMTP)
    notifier = EmailNotifier(host="smtp.example.com", user="u", password="p", sender="bot@example.com")

    notifier.notify_cancellation(_clinic(), _CANCELLATION)

    assert len(_FakeSMTP.sent) == 1
    msg = _FakeSMTP.sent[0]
    assert msg["To"] == "owner@example.com"
    assert "Анулиран" in msg["Subject"]
    body = msg.get_content()
    assert "Преглед" in body  # non-PII service is included
    assert "0888" not in body  # ...but the erased phone/name must not leak


def test_email_notifier_cancellation_falls_back_without_host() -> None:
    spy = _SpyNotifier()
    EmailNotifier(host="", fallback=spy).notify_cancellation(_clinic(), _CANCELLATION)
    assert len(spy.cancellations) == 1
