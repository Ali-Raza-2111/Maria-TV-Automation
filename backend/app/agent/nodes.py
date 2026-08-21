import logging

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.types import interrupt
from langsmith.run_helpers import trace, traceable

from app.agent.pricing_engine import calculate_quote
from app.agent.prompts import SMART_AGENT_SYSTEM_PROMPT
from app.agent.schemas import AgentAction, LeadExtraction
from app.core.config import settings
from app.core.llm import extract_structured, get_chat_model  # noqa: F401
from app.db.leads import upsert_lead

logger = logging.getLogger(__name__)


@traceable(name="smart_agent_node", run_type="chain")
async def smart_agent_node(state: dict) -> dict:
    """Unified LLM brain using Structured Outputs (AgentAction).

    Generates the reply, computes an exact quote via the deterministic pricing
    engine when the TV sizes are known, extracts lead data, and persists to
    Postgres.

    Message handling depends on draft mode:
      * draft mode (default) — the reply is stored as ``draft_reply`` and the
        graph pauses in ``draft_approval_node`` for Maria to approve. Nothing
        is added to ``messages`` yet, so the transcript never holds a reply
        the customer never received.
      * live mode — the reply is appended to ``messages`` immediately.
    """
    messages = state.get("messages", [])
    last_msg = str(messages[-1].content) if messages else ""
    session_id = state.get("session_id", "default")

    full_messages = [SystemMessage(content=SMART_AGENT_SYSTEM_PROMPT)] + messages

    action: AgentAction | None = await extract_structured(AgentAction, full_messages)

    if not action:
        # Extraction outage (API limit, model down, bad response). The customer
        # gets NO reply at all — never a notice, never a canned question. The
        # lead is queued for Maria (needs_human=True) and the endpoints keep
        # quiet because draft_reply is None and no message is appended.
        logger.warning("Smart Agent extraction failed; escalating to human")
        upsert_lead(
            session_id,
            data={},
            needs_human=True,
            last_customer_message=last_msg,
        )
        return {
            "draft_reply": None,
            "needs_human": True,
            "conversation_stage": "active",
        }

    reply = action.reply_to_customer

    # Check if calculation is needed for pricing
    if action.ready_for_quote and action.tv_sizes:
        try:
            with trace(
                "pricing_engine",
                run_type="tool",
                inputs={
                    "tv_sizes": action.tv_sizes,
                    "bracket_required": bool(action.bracket_required),
                },
            ) as run:
                total, breakdown = calculate_quote(
                    action.tv_sizes, bool(action.bracket_required)
                )
                # The itemised breakdown is the deterministic figure the output
                # rails trust — surface it on the span for auditing the price.
                run.add_outputs({"total": total, "breakdown": breakdown})
            quote_text = (
                "Here is your exact quote:\n\n"
                f"{breakdown}\n\n"
                "To lock this in, please reply with your FULL NAME, ADDRESS, "
                "EMAIL, and MOBILE NUMBER so Maria can organise your booking."
            )
            reply = f"{reply}\n\n{quote_text}" if reply else quote_text
        except Exception as e:
            logger.error("Error calculating quote: %s", e)

    # Extract details to keep database synced
    extracted = await extract_structured(LeadExtraction, messages)
    lead_dict = extracted.model_dump() if extracted else {}
    if action.tv_sizes:
        lead_dict["tv_sizes"] = action.tv_sizes
    if action.bracket_required is not None:
        lead_dict["bracket_required"] = action.bracket_required

    # Save to PostgreSQL for Maria's Dashboard
    upsert_lead(
        session_id=session_id,
        data=lead_dict,
        needs_human=action.needs_human_handoff or settings.draft_mode,
        last_customer_message=last_msg,
    )

    if settings.draft_mode:
        # Hold the reply for Maria's approval; do not emit it to the transcript
        # until she approves it in the dashboard.
        return {
            "draft_reply": reply,
            "needs_human": action.needs_human_handoff,
            "extracted_lead_data": lead_dict,
            "conversation_stage": "active",
        }

    return {
        "messages": [AIMessage(content=reply)],
        "draft_reply": reply,
        "needs_human": action.needs_human_handoff,
        "extracted_lead_data": lead_dict,
        "conversation_stage": "active",
    }


@traceable(name="draft_approval_node", run_type="chain")
async def draft_approval_node(state: dict) -> dict:
    """Interruption node for Draft Mode.

    In draft mode the graph pauses here and ``interrupt`` raises the draft for
    the dashboard to approve. When Maria resumes with an approved/edited
    message, it is appended to the transcript as the reply that actually went
    out.

    In live mode this node is a no-op: ``smart_agent_node`` already appended
    the reply, and adding it again would duplicate the message.
    """
    draft = state.get("draft_reply", "")
    needs_human = state.get("needs_human", False)

    if settings.draft_mode:
        approval_data = interrupt(
            {
                "action": "request_approval",
                "draft": draft,
                "needs_human": needs_human,
            }
        )

        # When resumed, the approved message is the reply that gets delivered.
        if isinstance(approval_data, dict) and "approved_message" in approval_data:
            approved_msg = approval_data["approved_message"]
            # An empty approval means Maria rejected the draft — un-pause the
            # graph without appending anything to the transcript.
            if not (approved_msg or "").strip():
                return {}
            return {"messages": [AIMessage(content=approved_msg)]}

    return {}