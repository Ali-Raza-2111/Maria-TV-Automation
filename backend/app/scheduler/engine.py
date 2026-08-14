from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from app.scheduler.tasks import process_follow_ups
import logging

logger = logging.getLogger(__name__)

# Create the global scheduler instance
scheduler = AsyncIOScheduler()

def start_scheduler():
    """Starts the APScheduler background job."""
    # Run every 15 minutes
    scheduler.add_job(
        process_follow_ups,
        trigger=IntervalTrigger(minutes=15),
        id="follow_up_job",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("APScheduler started. Follow-up engine running every 15 minutes.")

def stop_scheduler():
    """Gracefully shut down the scheduler."""
    scheduler.shutdown()
    logger.info("APScheduler shut down.")