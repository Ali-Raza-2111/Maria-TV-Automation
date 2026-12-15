"""Database models.

The ``leads`` table is what Maria's dashboard will read. One row per
conversation (keyed by ``session_id``), updated in place as the agent learns
more.
"""

from datetime import datetime
from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Same value as the LangGraph thread_id
    session_id: Mapped[str] = mapped_column(
        String(128), unique=True, index=True, nullable=False
    )

    full_name: Mapped[str | None] = mapped_column(String(128))
    phone_number: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(128))
    address: Mapped[str | None] = mapped_column(Text)
    suburb: Mapped[str | None] = mapped_column(String(64))

    # Service & TV Info
    service_type: Mapped[str | None] = mapped_column(String(64))
    item_count: Mapped[int | None] = mapped_column(Integer)
    # Native Postgres array in production; JSON on SQLite so the smoke tests can
    # run against an in-memory database with no Postgres server.
    tv_sizes: Mapped[list[int] | None] = mapped_column(
        ARRAY(Integer).with_variant(JSON(), "sqlite")
    )
    bracket_required: Mapped[bool | None] = mapped_column(Boolean)
    quote_total: Mapped[float | None] = mapped_column(Float)

    # Pipeline state
    status: Mapped[str] = mapped_column(String(32), default="NEW", nullable=False)
    lead_temp: Mapped[str | None] = mapped_column(String(16))  # HOT, WARM, URGENT

    needs_human: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    handled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    notes: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32), default="web", nullable=False)

    message_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_customer_message: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    follow_up_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_follow_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    """One chat message in a conversation.

    The durable transcript. The LangGraph checkpointer keeps the state needed to
    resume the graph; this table keeps the record Maria reads in the dashboard
    and the customer sees in the widget. Transcript endpoints read from here, so
    a checkpoint/serialisation problem can no longer take a transcript down with
    it — and chat history is stored as a first-class DB table.
    """

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Same value as the LangGraph thread_id
    session_id: Mapped[str] = mapped_column(
        String(128), index=True, nullable=False
    )

    # "customer" | "agent"
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MetaEvent(Base):
    """Meta webhook ids already accepted by this application.

    Meta retries webhook deliveries when processing takes too long or the
    connection is interrupted. Keeping this key in Postgres makes handling
    idempotent across both concurrent deliveries and server restarts.
    """

    __tablename__ = "meta_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )