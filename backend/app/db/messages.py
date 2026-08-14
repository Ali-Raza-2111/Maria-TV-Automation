"""Chat message persistence.

The durable transcript. Messages are written at the API boundary (the /chat and
/approve endpoints) so exactly what reached the customer — and never a draft
that didn't — lands in the table. The graph nodes hold no SQL.
"""

import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.database import SessionLocal
from app.db.models import Message

logger = logging.getLogger(__name__)

CUSTOMER = "customer"
AGENT = "agent"


def add_message(session_id: str, role: str, content: str) -> None:
    """Append one message to a conversation's transcript.

    Written even if a later step fails: losing a DB write is bad, but it must
    not cost us the customer's message. Failing to store is logged, never
    raised, so a storage blip cannot turn into a customer-facing error.
    """
    content = (content or "").strip()
    if not content:
        return

    db: Session = SessionLocal()
    try:
        db.add(Message(session_id=session_id, role=role, content=content))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to store %s message for session %s", role, session_id)
    finally:
        db.close()


def list_messages(session_id: str) -> list[Message]:
    """The conversation transcript, oldest first."""
    db: Session = SessionLocal()
    try:
        return list(
            db.execute(
                select(Message)
                .where(Message.session_id == session_id)
                .order_by(Message.id.asc())
            ).scalars()
        )
    finally:
        db.close()


def delete_messages(session_id: str | None = None) -> None:
    """Delete one conversation's messages, or every conversation when None."""
    db: Session = SessionLocal()
    try:
        if session_id is None:
            from sqlalchemy import text

            db.execute(text("TRUNCATE TABLE messages RESTART IDENTITY CASCADE"))
        else:
            db.execute(delete(Message).where(Message.session_id == session_id))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to delete messages for session %s", session_id)
        raise
    finally:
        db.close()