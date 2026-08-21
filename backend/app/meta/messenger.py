"""Minimal Meta Graph API client for sending Messenger / Instagram messages.

The one place that talks to Meta on the way out. The webhook ingests inbound
messages; this module delivers replies, approved drafts, and the follow-up
engine's F1/F2/F3 nudges.
"""

import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Pin a stable, still-supported Graph API version. `/me/messages` works for
# both Messenger (Page PSIDs) and Instagram (IG-scoped IDs) with a page token.
GRAPH_API_VERSION = "v21.0"
MESSAGES_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}/me/messages"


async def get_profile_name(recipient_id: str) -> str | None:
    """Fetch a Messenger user's display name for a page PSID.

    This is how Maria's dashboard shows a real name instead of a bare session
    id. Best-effort: a missing token or a Graph error returns None and the
    conversation simply shows the generic fallback. Never raises.
    """
    if not settings.meta_page_access_token:
        logger.warning(
            "META_PAGE_ACCESS_TOKEN not configured; cannot fetch profile for %s",
            recipient_id,
        )
        return None

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{recipient_id}",
                params={
                    "fields": "name",
                    "access_token": settings.meta_page_access_token,
                },
            )
        resp.raise_for_status()
        name = (resp.json().get("name") or "").strip() or None
        if name:
            logger.info("Fetched Messenger profile name for %s: %s", recipient_id, name)
        return name
    except Exception:
        logger.info("Failed to fetch profile name for %s (falling back to generic)", recipient_id)
        return None


async def send_meta_message(recipient_id: str, text: str) -> bool:
    """Send one text message to a Messenger or Instagram user.

    ``recipient_id`` is the user's PSID / IG-scoped ID — the same value Meta
    sends as ``sender.id`` in the webhook, so our session_id doubles as the
    recipient. Returns True on success; never raises, so a Meta outage can't
    take a booking approval or a follow-up run down with it.
    """
    if not settings.meta_page_access_token:
        logger.warning(
            "META_PAGE_ACCESS_TOKEN not configured; cannot send message to %s",
            recipient_id,
        )
        return False

    text = (text or "").strip()
    if not text:
        return False

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                MESSAGES_URL,
                params={"access_token": settings.meta_page_access_token},
                json={"recipient": {"id": recipient_id}, "message": {"text": text}},
            )
        resp.raise_for_status()
        logger.info(
            "Sent Meta message to %s (mid=%s)",
            recipient_id,
            resp.json().get("message_id"),
        )
        return True
    except Exception:
        logger.exception("Failed to send Meta message to %s", recipient_id)
        return False