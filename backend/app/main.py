"""FastAPI application.

Import order matters on the first line: ``app.core.config`` exports the LangSmith
environment variables as an import side effect, and it has to run before any
LangChain/LangGraph module is imported or tracing won't attach.
"""

from app.core.config import settings  # noqa: F401  (must be imported first)
from app.scheduler.engine import start_scheduler, stop_scheduler
import asyncio
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command
from pydantic import BaseModel

from app.agent.graph import build_checkpointer, build_graph
from app.agent.prompts import LLM_UNAVAILABLE_MESSAGE
from app.agent.schemas import (
    ChatRequest,
    ChatResponse,
    ConversationListOut,
    ConversationOut,
    ConversationStats,
    HandledRequest,
    LeadOut,
    TranscriptMessage,
    TranscriptOut,
)
from app.db.database import init_db
from app.db.leads import conversation_stats, list_leads, mark_handled, delete_all_leads, upsert_lead
from app.db.messages import AGENT, CUSTOMER, add_message, list_messages
from app.guardrails.runner import guardrails


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Populated during lifespan startup.
state: dict[str, object] = {"graph": None, "pool": None}


def require_dashboard_token(x_dashboard_token: str = Header(default="")):
    """FastAPI dependency to secure dashboard endpoints.
    
    Fails closed: if no token is configured in settings, access is forbidden.
    """
    if not settings.dashboard_token:
        raise HTTPException(status_code=503, detail="Dashboard token not configured on server.")
    if not secrets.compare_digest(x_dashboard_token, settings.dashboard_token):
        raise HTTPException(status_code=403, detail="Invalid dashboard token.")


class ApproveDraftRequest(BaseModel):
    """Payload for Maria approving or editing a draft message."""
    approved_message: str

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Initialize Database
    init_db()

    # 2. Initialize LangGraph Checkpointer & Graph
    checkpointer, pool = await build_checkpointer(settings.psycopg_url)
    state["pool"] = pool
    state["graph"] = build_graph(checkpointer)
    logger.info("Agent ready (primary=%s fallback=%s)", settings.primary_model, settings.fallback_model)

    # 3. Start the Background Scheduler (Follow-Up Engine)
    start_scheduler()

    yield # App runs here

    # 4. Clean shutdown
    stop_scheduler()
    if state["pool"] is not None:
        await state["pool"].close()
        logger.info("Checkpointer pool closed")

app = FastAPI(
    title="Maria's TV Mounting — AI Lead Qualifier",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _last_ai_reply(messages: list) -> str:
    for message in reversed(messages or []):
        if isinstance(message, AIMessage):
            return str(message.content)
    return LLM_UNAVAILABLE_MESSAGE


def _transcript_messages(snapshot) -> list[TranscriptMessage]:
    """Turn a graph-state snapshot into the roles/customer-facing messages.

    System messages are prompt scaffolding; Maria reads the conversation, not
    our instructions to the model, so they are skipped.
    """
    messages = []
    for message in snapshot.values.get("messages", []):
        if isinstance(message, HumanMessage):
            role = "customer"
        elif isinstance(message, AIMessage):
            role = "agent"
        else:
            continue
        messages.append(TranscriptMessage(role=role, content=str(message.content)))
    return messages


def _is_paused_at_draft(snapshot) -> bool:
    return bool(snapshot.next and "draft_approval" in snapshot.next)


@app.get("/health")
async def health() -> dict[str, object]:
    return {"status": "ok", "agent_ready": state["graph"] is not None}


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest) -> ChatResponse:
    """One conversational turn.

    Order is deliberate: input rails -> graph -> output rails. The graph is only
    reached by messages that passed screening, and nothing reaches the customer
    without being screened on the way out.

    Every message that actually reaches the customer (and the customer's own
    messages) is persisted to the ``messages`` table as the durable transcript.
    In Draft Mode the agent reply is stored only when Maria approves it, so the
    transcript never contains a draft the customer never received.
    """
    graph = state["graph"]
    if graph is None:
        raise HTTPException(status_code=503, detail="Agent is still starting up.")

    # The customer said something — record it before anything can go wrong.
    await asyncio.to_thread(add_message, request.session_id, CUSTOMER, request.message)

    # --- Input rails ---
    verdict = await guardrails.check_input(request.message)
    if not verdict.allowed:
        logger.info("Turn blocked on input (%s) session=%s", verdict.reason, request.session_id)
        # Log to DB so Maria sees the handoff on her dashboard
        upsert_lead(
            session_id=request.session_id,
            data={"notes": f"Blocked by guardrail: {verdict.reason}"},
            needs_human=True,
            last_customer_message=request.message
        )
        replacement = verdict.replacement or LLM_UNAVAILABLE_MESSAGE
        await asyncio.to_thread(add_message, request.session_id, AGENT, replacement)
        return ChatResponse(
            reply=replacement,
            needs_human_handoff=True,
            session_id=request.session_id,
            blocked=True,
        )
    # --- Graph ---
    # session_id is the thread_id; the checkpointer loads prior history from it.
    config = {"configurable": {"thread_id": request.session_id}}
    try:
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=request.message)], "session_id": request.session_id},
            config=config,
        )
    except Exception:
        logger.exception("Graph execution failed for session %s", request.session_id)
        raise HTTPException(
            status_code=503,
            detail="Sorry, something went wrong on our end. Please try again.",
        )

    # --- CHECK IF PAUSED AT DRAFT APPROVAL ---
    current_state = await graph.aget_state(config)
    if current_state.next and "draft_approval" in current_state.next:
        logger.info("Draft mode paused for session %s", request.session_id)
        # The reply is not stored yet — it only reaches the transcript once
        # Maria approves it in the dashboard.
        return ChatResponse(
            reply="Thanks! Let me check on that for you.",
            needs_human_handoff=False,
            session_id=request.session_id,
            blocked=False,
            is_paused=True,
        )



    reply = _last_ai_reply(result.get("messages", []))
    needs_human = bool(result.get("needs_human"))

    # --- Output rails ---
    out_verdict = await guardrails.check_output(request.message, reply)
    if not out_verdict.allowed:
        logger.warning(
            "Reply rewritten by output rail (%s) session=%s", out_verdict.reason, request.session_id
        )
        reply = out_verdict.replacement or LLM_UNAVAILABLE_MESSAGE
        # A reply that tripped an output rail is a reply we don't fully trust —
        # put a human on it.
        needs_human = True

    # This is the reply that actually goes out — persist it to the transcript.
    await asyncio.to_thread(add_message, request.session_id, AGENT, reply)

    return ChatResponse(
        reply=reply,
        needs_human_handoff=needs_human,
        session_id=request.session_id,
        blocked=not out_verdict.allowed,
    )


# --- Maria's dashboard -----------------------------------------------------

@app.get("/leads", response_model=list[LeadOut])
async def leads(limit: int = 200, _: None = Depends(require_dashboard_token)) -> list[LeadOut]:
    """Raw lead rows. Same gate as the dashboard — it returns phone numbers."""
    rows = await asyncio.to_thread(list_leads, min(limit, 500))
    return [LeadOut.model_validate(row) for row in rows]


@app.get(
    "/conversations",
    response_model=ConversationListOut,
    dependencies=[Depends(require_dashboard_token)],
)
async def conversations(limit: int = 200) -> ConversationListOut:
    """Every conversation, newest activity first, plus the headline counts.

    One endpoint rather than two so the numbers and the list are read from the
    same moment. Maria's dashboard splits these into its two columns client-side
    off ``needs_human``/``handled`` — the server doesn't need to know about the
    layout, and re-filtering in the browser is free.
    """
    capped = max(1, min(limit, 500))
    rows, stats = await asyncio.gather(
        asyncio.to_thread(list_leads, capped),
        asyncio.to_thread(conversation_stats),
    )
    return ConversationListOut(
        stats=ConversationStats(**stats),
        conversations=[ConversationOut.model_validate(row) for row in rows],
    )


async def _draft_state(session_id: str) -> tuple[bool, str | None, bool]:
    """Best-effort read of the graph's draft metadata.

    Returns ``(is_paused, draft_reply, needs_human)``. This is metadata only —
    the transcript itself is served from the ``messages`` table — so a
    checkpointer outage must never take a transcript down with it. We log and
    degrade rather than raise.
    """
    graph = state["graph"]
    if graph is None:
        return False, None, False

    config = {"configurable": {"thread_id": session_id}}
    try:
        snapshot = await graph.aget_state(config)
    except Exception:
        logger.exception("Failed to load graph state for session %s", session_id)
        return False, None, False

    if snapshot is None or not snapshot.values:
        return False, None, False

    return (
        _is_paused_at_draft(snapshot),
        snapshot.values.get("draft_reply"),
        bool(snapshot.values.get("needs_human")),
    )


async def _transcript_out(session_id: str, *, not_found_on_empty: bool) -> TranscriptOut:
    """Build a TranscriptOut from the durable ``messages`` table.

    ``is_paused`` / ``draft_reply`` / ``needs_human`` come from graph state on a
    best-effort basis, so the transcript keeps working even if the checkpointer
    is unavailable.
    """
    rows = await asyncio.to_thread(list_messages, session_id)
    if not rows:
        if not_found_on_empty:
            raise HTTPException(status_code=404, detail="No conversation found.")
        return TranscriptOut(session_id=session_id, messages=[])

    is_paused, draft_reply, needs_human = await _draft_state(session_id)
    return TranscriptOut(
        session_id=session_id,
        messages=[TranscriptMessage(role=r.role, content=r.content) for r in rows],
        is_paused=is_paused,
        draft_reply=draft_reply,
        needs_human=needs_human,
    )


@app.get(
    "/conversations/{session_id}/messages",
    response_model=TranscriptOut,
    dependencies=[Depends(require_dashboard_token)],
)
async def conversation_messages(session_id: str) -> TranscriptOut:
    """The full transcript for one conversation.

    Served from the durable ``messages`` table. The LangGraph checkpointer owns
    the graph's resume state (and a hand-rolled query against its serialisation
    format would break the next time LangGraph changes), so we only read draft
    metadata from it, best-effort.
    """
    return await _transcript_out(session_id, not_found_on_empty=True)


@app.get("/chat/{session_id}/poll", response_model=TranscriptOut)
async def poll(session_id: str) -> TranscriptOut:
    """Lightweight public poll for the chat widget.

    In draft mode every reply pauses for Maria's approval, and the customer
    only receives a placeholder at send time. The widget polls this endpoint
    until ``is_paused`` flips to false, then renders the approved message.

    Security: the ``session_id`` is a client-generated UUID that already gates
    the conversation via ``/chat`` — this exposes no more than the customer
    could obtain by talking to the bot. The dashboard transcript endpoint stays
    behind the dashboard token.
    """
    return await _transcript_out(session_id, not_found_on_empty=False)


@app.post(
    "/conversations/{session_id}/approve",
    dependencies=[Depends(require_dashboard_token)],
)
async def approve_draft(session_id: str, request: ApproveDraftRequest) -> dict[str, object]:
    """Resumes the graph after Maria approves or edits the draft reply."""
    graph = state["graph"]
    if graph is None:
        raise HTTPException(status_code=503, detail="Agent is still starting up.")

    config = {"configurable": {"thread_id": session_id}}
    
    # Check if it's actually waiting for approval
    current_state = await graph.aget_state(config)
    if not current_state.next or "draft_approval" not in current_state.next:
        raise HTTPException(status_code=400, detail="This conversation is not waiting for draft approval.")


    try:
        # Command(resume=...) sends the payload back to the interrupt() inside draft_mode_node
        await graph.ainvoke(
            Command(resume={"approved_message": request.approved_message}),
            config=config
        )
        # The approved message is the reply that actually reaches the customer —
        # persist it to the durable transcript.
        await asyncio.to_thread(
            add_message, session_id, AGENT, request.approved_message
        )
        logger.info("Draft approved and resumed for session %s", session_id)
        return {"status": "approved", "session_id": session_id}
    except Exception:
        logger.exception("Failed to resume graph for session %s", session_id)
        raise HTTPException(status_code=500, detail="Failed to send approved message.")


@app.post(
    "/conversations/{session_id}/handled",
    dependencies=[Depends(require_dashboard_token)],
)
async def set_handled(session_id: str, request: HandledRequest) -> dict[str, object]:
    """Tick a lead off Maria's queue — or put it back if she clicked too fast.

    Reversible on purpose. The only way to leave the attention column is a
    deliberate click, and a mistaken one must not bury a live lead.
    """
    found = await asyncio.to_thread(mark_handled, session_id, request.handled)
    if not found:
        raise HTTPException(status_code=404, detail="No lead found for that session.")
    return {"session_id": session_id, "handled": request.handled}


@app.delete(
    "/conversations",
    dependencies=[Depends(require_dashboard_token)],
)
async def clear_all_conversations() -> dict[str, str]:
    """Delete all leads and chat history. For admin use."""
    await asyncio.to_thread(delete_all_leads)
    return {"status": "ok"}

# TODO(meta): /meta-webhook — GET for hub.challenge verification, POST for
# message ingest. Maps Meta's sender.id to session_id and reuses this same
# graph, so no agent changes are needed.