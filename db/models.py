"""SQLAlchemy ORM models.

Designed in the 2.0 declarative style and kept backend-agnostic (no SQLite-only
types) so we can migrate to Postgres later. JSON columns hold the small,
structured clinic config bits (working hours, services).
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Text, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all models."""


class Clinic(Base):
    __tablename__ = "clinics"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    timezone: Mapped[str] = mapped_column(default="Europe/Sofia")
    # {"0": ["09:00", "18:00"], ...} weekday (0=Mon) -> [open, close]. JSON keys
    # are strings; converted back to ints in the repository.
    working_hours: Mapped[dict] = mapped_column(JSON, default=dict)
    appointment_length_min: Mapped[int] = mapped_column(default=30)
    buffer_min: Mapped[int] = mapped_column(default=10)
    services: Mapped[list] = mapped_column(JSON, default=list)
    google_calendar_id: Mapped[str] = mapped_column(default="primary")
    phone: Mapped[str | None] = mapped_column(nullable=True)
    owner_email: Mapped[str | None] = mapped_column(nullable=True)
    owner_phone: Mapped[str | None] = mapped_column(nullable=True)

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="clinic")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(primary_key=True)  # uuid hex
    clinic_id: Mapped[str] = mapped_column(ForeignKey("clinics.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    clinic: Mapped["Clinic"] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", order_by="Message.id", cascade="all, delete-orphan"
    )
    bookings: Mapped[list["Booking"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str]  # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    clinic_id: Mapped[str] = mapped_column(ForeignKey("clinics.id"))
    patient_name: Mapped[str]
    phone: Mapped[str]
    service: Mapped[str]
    start_time: Mapped[str]  # ISO 8601 string for MVP
    calendar_event_id: Mapped[str | None] = mapped_column(nullable=True)
    calendar_link: Mapped[str | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(default="confirmed")
    consent_given: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped["Conversation"] = relationship(back_populates="bookings")


class SlotReservation(Base):
    """Short-lived hold on a slot to prevent concurrent double-booking.

    The unique (clinic_id, start_time) constraint is the actual lock: only one
    concurrent insert for a given slot succeeds. Rows expire (``expires_at``)
    so a crashed/failed booking can't hold a slot forever.
    """

    __tablename__ = "slot_reservations"
    __table_args__ = (UniqueConstraint("clinic_id", "start_time", name="uq_reservation_slot"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    clinic_id: Mapped[str] = mapped_column(ForeignKey("clinics.id"))
    start_time: Mapped[str]  # ISO 8601 (tz-aware)
    end_time: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
