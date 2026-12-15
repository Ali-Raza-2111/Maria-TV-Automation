"""Meta Messenger / Instagram webhook handling.

Inbound webhook events are turned into conversational turns against the same
LangGraph agent that powers the web chat widget. Meta's ``sender.id`` doubles
as the LangGraph ``thread_id`` (one line of translation, same as the web
widget's client-generated UUID), so Messenger, Instagram, and web leads all
land in the same ``leads`` table and Maria's dashboard needs no changes.

Delivery differs from the widget, which polls:
  * **Live mode** — the reply is sent straight back to Meta from this handler.
  * **Draft mode** — the customer receives NOTHING. No placeholder, no notice.
    The approved message is delivered by the ``/approve`` or ``/send`` endpoint
    when Maria approves, so a customer never receives a message that wasn't
    approved.
"""

import asyncio
import hashlib
import hmac
import json
import logging
from hashlib import sha256

from langchain_core.messages import AIMessage, HumanMessage

from app.agent.prompts import LLM_UNAVAILABLE_MESSAGE
from app.core.config import settings
from app.db.leads import upsert_lead
from app.db.meta_events import claim_event
from app.db.messages import AGENT, CUSTOMER, add_message
from app.guardrails.runner import guardrails
from app.meta.messenger import get_profile_name, send_meta_message

logger = logging.getLogger(__name__)


def validate_signature(raw_body: bytes, signature: str | None) -> bool:
    """Check the ``X-Hub-Signature-256`` header against the app secret.

    When no app secret is configured the check is skipped (validation is
    optional in Meta's setup). When one is set it fails closed: a missing or
    mismatched signature is rejected, never accepted.
    """
    if not settings.meta_app_secret:
        return True
    if not signature:
        return False
    expected = "sha256=" + hmac.new(
        settings.meta_app_secret.encode(), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def parse_event(event: dict) -> tuple[str, str, str] | None:
    """Extract ``(session_id, text)`` from one messaging event, or None to ignore.

    Ignored events: deliveries, read receipts, echoes of messages we sent, and
    messages with no text (photos, stickers) — a lead with no words still gets
    the agent's standard prompt, but only when the customer has actually typed
    something or tapped a postback.
    """
    sender = event.get("sender") or {}
    sender_id = sender.get("id")
    if not sender_id:
        return None

    if "message" in event:
        msg = event.get("message") or {}
        if msg.get("is_echo"):
            return None
        text = (msg.get("text") or "").strip()
    elif "postback" in event:
        text = ((event.get("postback") or {}).get("payload") or "").strip()
    else:
        # delivery / read / account_linking — nothing to act on.
        return None

    if not text:
        return None
    message = event.get("message") or event.get("postback") or {}
    provider_id = message.get("mid") or message.get("payload")
    event_id = str(provider_id or "").strip()
    if not event_id:
        event_id = sha256(
            json.dumps(
                {
                    "sender": str(sender_id),
                    "timestamp": event.get("timestamp"),
                    "text": text,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
    return str(sender_id), text, event_id


async def _run_turn(session_id: str, text: str, graph) -> None:
    """One conversational turn from a Meta message.

    Mirrors the ``/chat`` endpoint's order: customer message persisted first,
    then input rails -> graph -> output rails, with delivery shaped by draft
    mode. ``session_id`` is Meta's ``sender.id``, so the lead row and graph
    thread are shared with everything else.
    """
    # The customer said something — record it before anything can go wrong.
    await asyncio.to_thread(add_message, session_id, CUSTOMER, text)

    # Pre-seed the lead with source="meta" so the node's later upsert (which
    # defaults to "web") keeps this lead in the Meta bucket.
    upsert_lead(session_id, data={}, source="meta", last_customer_message=text)

    # Best-effort: resolve the Messenger display name for this sender so
    # Maria's dashboard shows a real customer name on every Meta chat (matching
    # what Business Suite shows). Fails silently to the generic fallback.
    profile_name = await get_profile_name(session_id)
    if profile_name:
        upsert_lead(session_id, data={"full_name": profile_name}, source="meta")

    # --- Input rails ---
    verdict = await guardrails.check_input(text)
    if not verdict.allowed:
        logger.info("Meta turn blocked on input (%s) session=%s", verdict.reason, session_id)
        upsert_lead(
            session_id,
            data={"notes": f"Blocked by guardrail: {verdict.reason}"},
            needs_human=True,
            last_customer_message=text,
        )
        replacement = verdict.replacement or LLM_UNAVAILABLE_MESSAGE
        await asyncio.to_thread(add_message, session_id, AGENT, replacement)
        await send_meta_message(session_id, replacement)
        return

    # --- Graph ---
    # session_id is Meta's sender.id. The metadata rides into every node's
    # LangSmith span so a Meta trace is searchable by session and channel.
    config = {
        "configurable": {"thread_id": session_id},
        "metadata": {
            "session_id": session_id,
            "channel": "meta",
            "draft_mode": settings.draft_mode,
        },
        "tags": ["channel:meta"],
    }
    try:
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=text)], "session_id": session_id},
            config=config,
        )
    except Exception:
        # API limit / LLM outage that escaped the node's own fallback. The
        # customer gets NO message — silently escalate to Maria's dashboard so
        # the lead is never lost and nothing canned is ever sent.
        logger.exception("Graph turn failed for session %s; escalating to human", session_id)
        upsert_lead(
            session_id,
            data={},
            needs_human=True,
            last_customer_message=text,
        )
        return

    # --- Draft mode: paused at draft_approval ---
    current_state = await graph.aget_state(config)
    if current_state.next and "draft_approval" in current_state.next:
        # Absolute silence until Maria approves. The customer receives NOTHING
        # here — no placeholder, no notice. The approved reply is delivered to
        # Meta by the /approve or /send endpoint, so no unapproved text ever
        # reaches the customer's thread.
        logger.info("Meta draft paused for session %s (nothing sent)", session_id)
        return

    # --- Live mode ---
    # The node sets draft_reply to this turn's outbound text. Empty means the
    # agent hit an outage — no message at all goes to the customer (never a
    # canned reply), and the lead sits on Maria's dashboard.
    reply = (result.get("draft_reply") or "").strip()
    needs_human = bool(result.get("needs_human"))

    if not reply:
        logger.info("No outbound reply for session %s (agent outage, escalated)", session_id)
        return

    # --- Output rails ---
    out_verdict = await guardrails.check_output(text, reply)
    if not out_verdict.allowed:
        logger.warning(
            "Meta reply rewritten by output rail (%s) session=%s",
            out_verdict.reason,
            session_id,
        )
        reply = out_verdict.replacement or LLM_UNAVAILABLE_MESSAGE
        needs_human = True

    await asyncio.to_thread(add_message, session_id, AGENT, reply)
    await send_meta_message(session_id, reply)


async def handle_event(event: dict, graph) -> None:
    """Process one messaging event if it carries a customer message."""
    parsed = parse_event(event)
    if parsed is None:
        return
    session_id, text, event_id = parsed
    if not await asyncio.to_thread(claim_event, event_id):
        return
    await _run_turn(session_id, text, graph)


async def process_meta_payload(payload: dict, graph) -> None:
    """Run every messaging event in a webhook payload.

    Events are isolated so one failure (a single LLM call timing out, say)
    can't stop the rest of the batch from being handled.
    """
    for entry in payload.get("entry", []):
        for event in entry.get("messaging", []):
            try:
                await handle_event(event, graph)
            except Exception:
                logger.exception("Failed to handle Meta messaging event")


def payload_from_body(raw_body: bytes) -> dict | None:
    """Parse the raw webhook body, returning None when it isn't JSON."""
    try:
        return json.loads(raw_body)
    except json.JSONDecodeError:
        logger.warning("Meta webhook delivered a non-JSON body")
        return None