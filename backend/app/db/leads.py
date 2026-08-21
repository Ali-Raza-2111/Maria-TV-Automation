"""Lead persistence.

Kept out of the graph nodes so they hold no SQL, and so the merge rule below
lives in exactly one place.
"""

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from datetime import datetime, timedelta, timezone
from app.db.database import SessionLocal
from app.db.models import Lead

logger = logging.getLogger(__name__)

_EXTRACTABLE = (
    "full_name", "phone_number", "email", "address", "suburb", 
    "service_type", "item_count", "tv_sizes", "bracket_required", 
    "quote_total", "lead_temp", "notes"
)
def upsert_lead(
    session_id: str,
    data: dict[str, Any],
    *,
    needs_human: bool = False,
    source: str = "web",
    message_count: int | None = None,
    last_customer_message: str | None = None,
) -> dict[str, Any]:
    """Create or update the lead row for ``session_id``.

    Merge rule: a new value only overwrites an existing one when the new value is
    non-empty. Extraction runs every turn against a growing transcript, and a
    model that forgets a detail it read three messages ago must not be able to
    erase a phone number Maria needs. Nulls never clobber.

    Returns the merged state of the lead's extractable fields, so the caller can
    put it back into graph state without a second query.
    """
    db: Session = SessionLocal()
    try:
        lead = db.execute(
            select(Lead).where(Lead.session_id == session_id)
        ).scalar_one_or_none()

        if lead is None:
            lead = Lead(session_id=session_id, source=source)
            db.add(lead)

        for field in _EXTRACTABLE:
            new_value = data.get(field)
            if isinstance(new_value, str):
                new_value = new_value.strip() or None
            if new_value is not None:
                setattr(lead, field, new_value)

        # Dashboard columns. Unlike the extracted fields these are derived from
        # the transcript rather than from the model, so they're always safe to
        # overwrite with the latest value.
        if message_count is not None:
            lead.message_count = message_count
            
        if last_customer_message:
            lead.last_customer_message = last_customer_message.strip()[:500]
            
            # --- FOLLOW-UP ENGINE TRIGGER ---
            # If the customer just sent a message, they are no longer silent.
            # Reset the follow-up sequence to F1 (+24h) and clear the count.
            lead.follow_up_count = 0
            lead.next_follow_up_at = datetime.now(timezone.utc) + timedelta(hours=24)

        # Latches on: once a conversation has needed a human, it still does.
        # Clearing this on a later turn would drop it off Maria's queue.
        if needs_human:
            lead.needs_human = True
            # A fresh escalation reopens a lead Maria had already ticked off —
            # otherwise a customer who comes back with a new question stays
            # invisible to her.
            lead.handled = False
            
            # --- FOLLOW-UP ENGINE CANCEL ---
            # Maria is handling this. Stop the automated follow-ups.
            lead.next_follow_up_at = None

        db.commit()
        db.refresh(lead)

        return {field: getattr(lead, field) for field in _EXTRACTABLE}
    except Exception:
        db.rollback()
        logger.exception("Failed to upsert lead for session %s", session_id)
        # Returning the attempted data rather than raising: losing a DB write is
        # bad, but it must not cost us the customer's reply.
        return {k: v for k, v in data.items() if k in _EXTRACTABLE}
    finally:
        db.close()

def get_lead(session_id: str) -> Lead | None:
    """Fetch one lead row by session_id, or None. Used by the webhook path to
    learn a lead's ``source`` so approved drafts go back to the right channel."""
    db: Session = SessionLocal()
    try:
        return db.execute(
            select(Lead).where(Lead.session_id == session_id)
        ).scalar_one_or_none()
    finally:
        db.close()


def list_leads(limit: int = 200) -> list[Lead]:
    """Newest activity first — what Maria's dashboard reads.

    Ordered by ``updated_at``, not ``created_at``: the conversation that just got
    a reply is the one she wants at the top, not the one that started earliest.
    """
    db: Session = SessionLocal()
    try:
        return list(
            db.execute(
                select(Lead).order_by(Lead.updated_at.desc()).limit(limit)
            ).scalars()
        )
    finally:
        db.close()


def conversation_stats() -> dict[str, int]:
    """Headline counts for the dashboard, aggregated in the database.

    Counted over every row rather than over the returned page: the list endpoint
    is capped at a few hundred conversations, and a count derived from that page
    would quietly start understating the total on the day Maria gets busy.
    """
    db: Session = SessionLocal()
    try:
        row = db.execute(
            select(
                func.count().label("total"),
                # "Active" means still with the agent. Escalated conversations
                # move to Maria's column; they are not counted twice.
                func.count().filter(Lead.needs_human.is_(False)).label("active"),
                func.count()
                .filter(Lead.needs_human.is_(True), Lead.handled.is_(False))
                .label("needs_attention"),
                func.count().filter(Lead.handled.is_(True)).label("handled"),
                func.count()
                .filter(Lead.phone_number.is_not(None))
                .label("with_phone_number"),
            ).select_from(Lead)
        ).one()
        return {
            "total": row.total or 0,
            "active": row.active or 0,
            "needs_attention": row.needs_attention or 0,
            "handled": row.handled or 0,
            "with_phone_number": row.with_phone_number or 0,
        }
    finally:
        db.close()


def mark_handled(session_id: str, handled: bool = True) -> bool:
    """Tick a lead off (or back onto) Maria's queue. False if no such lead."""
    db: Session = SessionLocal()
    try:
        lead = db.execute(
            select(Lead).where(Lead.session_id == session_id)
        ).scalar_one_or_none()
        if lead is None:
            return False

        lead.handled = handled
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Failed to mark lead %s handled", session_id)
        raise
    finally:
        db.close()


def delete_all_leads() -> None:
    """Clear all leads, chat transcripts, and LangGraph checkpointer state."""
    from sqlalchemy import text
    db: Session = SessionLocal()
    try:
        db.execute(text("TRUNCATE TABLE leads RESTART IDENTITY CASCADE"))
        # Clear the durable chat transcript
        db.execute(text("TRUNCATE TABLE messages RESTART IDENTITY CASCADE"))
        # Clear LangGraph PostgresSaver tables as well
        db.execute(text("TRUNCATE TABLE checkpoints, checkpoint_blobs, checkpoint_writes RESTART IDENTITY CASCADE"))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to delete all leads")
        raise
    finally:
        db.close()
