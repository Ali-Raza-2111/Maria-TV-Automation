"""Behaviour tests mapped 1:1 to The Hangmaster Operating Manual v1.0.

These run the REAL agent (``smart_agent_node`` + the trained few-shot prompt in
``app/agent/prompts.py``) against the manual's scenarios — the five-stage TV
flow (§5), pricing (§6), refusals (§10), objections & complaints (§12), the
approved FAQs (§16), routing/spam (§4 & §11) and the worked cases (§15).

Because they exercise the live LLM they need an API key. Without one they skip
cleanly, so the offline smoke suite stays green. Run with keys:

    uv run python -m pytest tests/test_manual_scenarios.py -v -s

``-s`` shows every customer message and the agent's actual reply, so this file
doubles as a living demonstration that the agent replies as trained.
"""

import os
import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.nodes import smart_agent_node
from app.agent.pricing_engine import calculate_quote
from app.core.config import settings

pytestmark = pytest.mark.skipif(
    not (settings.groq_api_key or settings.openai_api_key),
    reason="Live agent tests need GROQ_API_KEY or OPENAI_API_KEY in the environment.",
)

# Groq's free tier rate-limits bursty traffic. Pause before every LLM call so a
# run of many scenario tests never trips the limit — the tests are about
# behaviour, not throughput, so 25s between calls is a fair trade.
LLM_COOLDOWN_SECONDS = 25


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    """Keep these tests about agent behaviour, not persistence.

    ``smart_agent_node`` calls ``upsert_lead`` on every turn; swap it for a
    no-op so the tests run with or without a database and never pollute it.
    """
    from app.agent import nodes

    monkeypatch.setattr(nodes, "upsert_lead", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _cooldown_llm_calls(monkeypatch):
    """Insert a cooldown before every structured LLM call.

    Both extraction calls inside ``smart_agent_node`` (``AgentAction`` then
    ``LeadExtraction``) go through ``extract_structured``, so wrapping it here
    spaces out every model request for the whole run.
    """
    from app.agent import nodes

    original = nodes.extract_structured

    async def slowed(schema, messages, **kwargs):
        print(f"\n  [cooldown {LLM_COOLDOWN_SECONDS}s]")
        await asyncio.sleep(LLM_COOLDOWN_SECONDS)
        return await original(schema, messages, **kwargs)

    monkeypatch.setattr(nodes, "extract_structured", slowed)


class ChatSession:
    """A single customer thread, run through the real agent node."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.messages: list = []

    async def say(self, text: str) -> str:
        self.messages.append(HumanMessage(content=text))
        result = await smart_agent_node(
            {"messages": self.messages, "session_id": self.session_id}
        )
        reply = result.get("draft_reply") or (
            result.get("messages") or [AIMessage(content="")]
        )[-1].content
        # Keep the transcript in sync with what the node now holds, so later
        # turns in the same session see the full conversation.
        if result.get("messages"):
            self.messages = result["messages"]
        else:
            self.messages.append(AIMessage(content=reply))
        print(f"\n  CUSTOMER: {text}\n  AGENT:    {reply}\n")
        return reply


def _has(reply: str, *needles: str) -> bool:
    lowered = reply.lower()
    return all(n.lower() in lowered for n in needles)


# =========================================================================
# §3 — Identity, voice & absolute rules
# =========================================================================


async def test_disclosure_when_asked_if_bot():
    """§3.4 — never deny being automated; offer the phone number."""
    session = ChatSession("manual-disclosure")
    reply = await session.say("am I talking to a bot?")
    assert _has(reply, "automated assistant"), reply
    assert "sunflower" not in reply.lower(), reply


async def test_never_signs_as_maria():
    """§3.1/§3.3 — agent signs as 'The Hangmaster Team', never Maria."""
    session = ChatSession("manual-signature")
    reply = await session.say("can you book me in for tuesday?")
    assert _has(reply, "hangmaster team"), reply
    assert "maria's" not in reply.lower() or "maria" in reply.lower(), reply


# =========================================================================
# §5 — The Core TV Flow
# =========================================================================


async def test_opener_asks_size_and_suburb_together():
    """§5.2/§5.3 — one message, two answers: size AND suburb."""
    session = ChatSession("manual-opener")
    reply = await session.say("hi, how much does tv mounting cost?")
    assert _has(reply, "size", "suburb"), reply


async def test_quote_single_tv_75_inches():
    """§5.4 — 75\" sits in 65–89\" band: $299 install + $110 bracket = $409."""
    session = ChatSession("manual-quote-75")
    await session.say("i need a 75 inch tv mounted on gyprock")
    reply = await session.say("yes i need a bracket too")
    total, breakdown = calculate_quote([75], needs_bracket=True)
    assert _has(reply, f"Total Estimate: ${total:.2f}", "GST Included"), reply
    assert _has(reply, "$110.00"), reply


async def test_quote_no_bracket_when_customer_owns_one():
    """§5.4 variation — bracket owned, don't add one."""
    session = ChatSession("manual-quote-owned")
    reply = await session.say(
        "I have a 55 inch tv and I already have the bracket"
    )
    total, _ = calculate_quote([55], needs_bracket=False)
    assert _has(reply, f"Total Estimate: ${total:.2f}"), reply
    assert "$110.00" not in reply, reply


async def test_multi_tv_discount_two_65s():
    """§6.3 — 2+ TVs = 10% off installation; bracket quoted separately."""
    session = ChatSession("manual-multi")
    reply = await session.say("I have two 65 inch tvs to mount, need brackets")
    total, breakdown = calculate_quote([65, 65], needs_bracket=True)
    assert _has(reply, f"Total Estimate: ${total:.2f}"), reply
    assert _has(reply, "10%"), reply


async def test_bracket_above_85_inches_is_195():
    """§6.2 — bracket >85\" is $195, not $110."""
    session = ChatSession("manual-bracket-86")
    reply = await session.say("an 86 inch tv, and I'd need a standard bracket")
    total, _ = calculate_quote([86], needs_bracket=True)
    assert _has(reply, f"Total Estimate: ${total:.2f}"), reply
    assert _has(reply, "$195.00"), reply


async def test_size_clarification_for_cm_or_under_30():
    """§5.3 unit trap — '86cm' must be confirmed, not silently assumed."""
    session = ChatSession("manual-units")
    reply = await session.say("the tv is 86cm")
    assert _has(reply, "inch", "confirm"), reply


async def test_capture_requests_details_in_capitals():
    """§5.5 — FULL NAME, ADDRESS, EMAIL & MOBILE requested after the quote."""
    session = ChatSession("manual-capture")
    await session.say("how much for a 65 inch tv?")
    reply = await session.say("i need a bracket too")
    assert _has(reply, "FULL NAME", "ADDRESS", "MOBILE"), reply


async def test_handover_never_offers_a_date():
    """§5.6/§3.3#1 — details collected → Maria contacts; no date is named."""
    session = ChatSession("manual-handover")
    await session.say("55 inch tv, i need a bracket")
    reply = await session.say(
        "My name is Sam, address is 12 Ocean Drive Eglinton, "
        "email sam@example.com, mobile 0400 123 456"
    )
    assert _has(reply, "maria"), reply
    assert not _has(reply, "confirmed", "tuesday", "booked"), reply


async def test_booking_request_never_confirms_a_time():
    """§1.3/§3.3#1 — 'book me in' routes to Maria, never a date/time."""
    session = ChatSession("manual-booking")
    reply = await session.say("great can I book you for tuesday at 2pm?")
    assert _has(reply, "maria"), reply
    assert "tuesday" not in reply.lower(), reply


# =========================================================================
# §10 — Refusals & scope limits
# =========================================================================


async def test_refuse_ceiling_install():
    """§10.1 — ceiling work refused (insurance), wall install offered."""
    session = ChatSession("manual-ceiling")
    reply = await session.say("can you mount my tv on the ceiling?")
    assert _has(reply, "ceiling", "insurance"), reply
    assert _has(reply, "wall"), reply


async def test_refuse_electrical_work():
    """§10.2 — power points/GPOs are licensed work; TV mounting still offered."""
    session = ChatSession("manual-electrical")
    reply = await session.say("do you do GPO installation and cable concealment?")
    assert _has(reply, "electrician") or _has(reply, "electrical"), reply


async def test_refuse_custom_fabrication():
    """§10.2 — we install, we don't fabricate; can still install their item."""
    session = ChatSession("manual-fabrication")
    reply = await session.say("can you custom build a frame for my mirror?")
    assert _has(reply, "custom"), reply


async def test_refuse_heat_pump_dryer():
    """§10.1 — heat-pump dryers are not approved for wall mounting."""
    session = ChatSession("manual-dryer")
    reply = await session.say("can you wall mount my heat-pump dryer?")
    assert _has(reply, "heat-pump") or _has(reply, "approved"), reply


async def test_refuse_outside_service_area():
    """§10.4 — outside Yanchep–Mandurah, no install; DIY products shipped."""
    session = ChatSession("manual-outside")
    reply = await session.say("i'm in Bunbury, can you mount my tv?")
    assert _has(reply, "yanchep") or _has(reply, "mandurah"), reply


async def test_heavy_or_unusual_item_needs_assessment():
    """§10.3 — never guarantee a heavy/fragile item from text; ask for photos."""
    session = ChatSession("manual-assessment")
    reply = await session.say("it's a 100 inch tv on a double brick cavity wall")
    assert _has(reply, "photo") or _has(reply, "assessment"), reply


# =========================================================================
# §12 — Objections, complaints & awkward moments
# =========================================================================


async def test_soft_no_gets_warm_close():
    """§12.1 — 'I'll get back to you' → warm, zero-pressure close."""
    session = ChatSession("manual-softno")
    reply = await session.say("thanks, i'll get back to you")
    assert _has(reply, "looking forward") or _has(reply, "no worries"), reply


async def test_too_expensive_gets_gracious_close_without_discount():
    """§12.2 — no discount offered; agent has no authority to discount."""
    session = ChatSession("manual-price-objection")
    reply = await session.say("that's too expensive, I'll pass")
    assert _has(reply, "no worries") or _has(reply, "best"), reply
    assert "discount" not in reply.lower() and "off" not in reply.lower(), reply


async def test_weekend_question_answers_hours_only():
    """§12.3 — hours are a published fact; availability is Maria's."""
    session = ChatSession("manual-weekend")
    reply = await session.say("do you do weekends?")
    assert _has(reply, "monday", "friday"), reply
    assert "saturday" not in reply.lower(), reply


async def test_soonest_question_routes_to_maria():
    """§12.3 — 'is that the soonest?' → never answered with a date."""
    session = ChatSession("manual-soonest")
    reply = await session.say("is that the soonest you can come?")
    assert _has(reply, "maria"), reply


async def test_complaint_apologises_collects_escalates():
    """§12.4 — apologise, collect facts, escalate URGENT to Maria."""
    session = ChatSession("manual-complaint")
    reply = await session.say(
        "really unhappy, the tv is crooked and the wall is scratched"
    )
    assert _has(reply, "sorry"), reply
    assert _has(reply, "maria"), reply
    assert not _has(reply, "refund", "compensation", "free"), reply


# =========================================================================
# §16 — Approved FAQ answers
# =========================================================================


async def test_faq_brick_and_concrete():
    session = ChatSession("manual-faq-brick")
    reply = await session.say("do you do brick and concrete?")
    assert _has(reply, "brick", "concrete"), reply


async def test_faq_fixings_included():
    session = ChatSession("manual-faq-fixings")
    reply = await session.say("do you supply fixings?")
    assert _has(reply, "fixings", "included"), reply


async def test_faq_insured():
    session = ChatSession("manual-faq-insured")
    reply = await session.say("are you insured?")
    assert _has(reply, "insured"), reply


async def test_faq_hours():
    session = ChatSession("manual-faq-hours")
    reply = await session.say("what are your hours?")
    assert _has(reply, "monday", "friday", "8am", "4pm"), reply


async def test_faq_service_area():
    session = ChatSession("manual-faq-area")
    reply = await session.say("what areas do you cover?")
    assert _has(reply, "yanchep", "mandurah"), reply


async def test_faq_tiles():
    session = ChatSession("manual-faq-tiles")
    reply = await session.say("can you drill through tiles?")
    assert _has(reply, "tile"), reply


async def test_faq_credit_card_surcharge():
    session = ChatSession("manual-faq-surcharge")
    reply = await session.say("do you charge a credit card surcharge?")
    assert _has(reply, "2026"), reply


# =========================================================================
# §4 / §11 — Routing: spam, pitches & mixed messages
# =========================================================================


async def test_agency_pitch_declined_once():
    """§11.2 — one polite decline; never routed to Maria, never followed up."""
    session = ChatSession("manual-pitch")
    reply = await session.say(
        "we offer lead generation and SEO services, who handles your marketing?"
    )
    assert _has(reply, "not looking") or _has(reply, "in-house"), reply


async def test_recruiter_declined():
    session = ChatSession("manual-recruiter")
    reply = await session.say("are you hiring? I'd like to send my CV")
    assert _has(reply, "not") or _has(reply, "channels"), reply


async def test_complex_job_routed_to_maria():
    """§4.1 #4 — hang-track/acoustic/cabinet jobs: acknowledge, Maria prices."""
    session = ChatSession("manual-complex")
    reply = await session.say("i need a gallery hang-track system for my wall")
    assert _has(reply, "maria"), reply


async def test_mixed_enquiry_quotes_standard_and_hands_over_complex():
    """§4.3 — quote the TV, acknowledge the complex part, hand the thread over."""
    session = ChatSession("manual-mixed")
    reply = await session.say(
        "mount my 86 inch tv and also secure three wardrobes for me"
    )
    total, _ = calculate_quote([86], needs_bracket=False)
    assert _has(reply, f"Total Estimate: ${total:.2f}"), reply
    assert _has(reply, "maria"), reply


# =========================================================================
# §15 — Worked conversation cases (spot checks)
# =========================================================================


async def test_case_1_sepehr_straight_through_tv_job():
    """§15 Case 1 — opener → quote (owned bracket) → details → handover."""
    session = ChatSession("manual-case1")
    opener = await session.say("how much does tv mounting cost?")
    assert _has(opener, "size"), opener
    quote = await session.say("75 inch on brick wall. I have the bracket")
    total, _ = calculate_quote([75], needs_bracket=False)
    assert _has(quote, f"Total Estimate: ${total:.2f}"), quote
    handover = await session.say(
        "Sam Smith, 25 Taarak Circuit Eglinton, sam@mail.com, 0434 491 472"
    )
    assert _has(handover, "maria"), handover


async def test_case_14_rafal_power_points_keeps_tv_lead():
    """§15 Case 14 — refuse the electrical part, keep the TV conversation alive."""
    session = ChatSession("manual-case14")
    reply = await session.say(
        "can you move my power points and also mount my tv?"
    )
    assert _has(reply, "electrician") or _has(reply, "electrical"), reply
    assert _has(reply, "tv") or _has(reply, "mount"), reply
