import logging
from datetime import datetime, timedelta, timezone

# AWST is UTC+8. Meta's 24-hour window and our 8am-8pm quiet hours need local time.
AWST = timezone(timedelta(hours=8))

from sqlalchemy import select
from app.db.database import SessionLocal
from app.db.models import Lead
from app.meta.messenger import send_meta_message

logger = logging.getLogger(__name__)

async def process_follow_ups():
    """Checks the database for silent threads and triggers F1/F2/F3."""
    logger.info("Running Follow-Up Engine...")
    
    # Get current time in UTC (for DB comparison) and AWST (for quiet hours)
    now_utc = datetime.now(timezone.utc)
    now_awst = now_utc.astimezone(AWST)

    # Quiet hours rule: No messages between 8:00pm and 8:00am Perth time
    if not (8 <= now_awst.hour < 20):
        logger.info("Outside of follow-up hours (8am-8pm AWST). Skipping.")
        return

    db = SessionLocal()
    try:
        # Find leads that are due for a follow-up. Meta-only: the widget has no
        # outbound channel, so a Messenger/Instagram thread is the only place
        # these nudges can actually be delivered.
        stale_leads = db.execute(
            select(Lead)
            .where(Lead.source == "meta")
            .where(Lead.handled == False)
            .where(Lead.needs_human == False) # Don't follow up if Maria is talking to them
            .where(Lead.next_follow_up_at != None)
            .where(Lead.next_follow_up_at <= now_utc) # Time has passed
            .where(Lead.follow_up_count < 3) # Max 3 follow-ups rule
        ).scalars().all()

        for lead in stale_leads:
            await send_follow_up(lead, db)
            
        db.commit()
    except Exception as e:
        logger.error(f"Follow-up engine error: {e}")
        db.rollback()
    finally:
        db.close()

async def send_follow_up(lead: Lead, db):
    """Generates and 'sends' the appropriate follow-up message."""
    
    count = lead.follow_up_count
    msg = ""
    next_interval = None

    if count == 0:
        # F1: +24H Soft Nudge
        msg = f"Hi {lead.full_name or ''}, just checking in on your TV installation — did you manage to find the screen size? Once I have that I can give you an exact price straight away."
        next_interval = timedelta(days=2) # F2 is +3 days from F1
    elif count == 1:
        # F2: +3D Value Message
        msg = f"Hi {lead.full_name or ''}, just following up on the quote. We include a lifetime workmanship guarantee and police-cleared technicians. Let me know if you'd like to book!"
        next_interval = timedelta(days=4) # F3 is +7 days from original
    elif count == 2:
        # F3: +7D Final Close
        msg = f"Hi {lead.full_name or ''}, I won't keep chasing — just wanted to leave the door open. Your quote still stands whenever you're ready. Have a great day!"
        next_interval = None # Stop sequence

    logger.info(f"Sending Follow-up F{count+1} for session {lead.session_id}")

    # --- SEND THE MESSAGE VIA THE META GRAPH API ---
    sent = await send_meta_message(lead.session_id, msg)
    if not sent:
        # Don't burn the sequence on a message that never went out.
        logger.warning(
            "Follow-up F%d not delivered for session %s; not advancing",
            count + 1,
            lead.session_id,
        )
        return

    # --- UPDATE THE DATABASE ---
    lead.follow_up_count = count + 1
    if next_interval:
        # Schedule the next one
        lead.next_follow_up_at = datetime.now(timezone.utc) + next_interval
    else:
        # Sequence complete
        lead.next_follow_up_at = None
        lead.status = "DECLINED" # Mark as declined/closed since they ignored 3 messages

    db.add(lead)