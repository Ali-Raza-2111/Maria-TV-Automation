"""Durable idempotency keys for Meta webhook deliveries."""

import logging

from sqlalchemy.exc import IntegrityError

from app.db.database import SessionLocal
from app.db.models import MetaEvent

logger = logging.getLogger(__name__)


def claim_event(event_id: str) -> bool:
    """Return True only for the first delivery of a Meta event."""
    db = SessionLocal()
    try:
        db.add(MetaEvent(event_id=event_id))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        logger.info("Ignoring duplicate Meta event %s", event_id)
        return False
    except Exception:
        db.rollback()
        logger.exception("Failed to record Meta event %s", event_id)
        raise
    finally:
        db.close()
