from typing import Annotated, Any, TypedDict

from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """Single source of truth for the graph state.

    Imported by ``graph.py``; do not redefine it there or the two copies
    drift. ``session_id`` is the LangGraph ``thread_id`` and is passed in the
    input dict on every turn so nodes can persist leads without re-deriving
    the thread.
    """
    messages: Annotated[list, add_messages]
    session_id: str
    needs_human: bool
    conversation_stage: str
    extracted_lead_data: dict[str, Any]
    draft_reply: str | None