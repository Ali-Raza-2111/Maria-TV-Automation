from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph

from app.agent.nodes import draft_approval_node, smart_agent_node
from app.agent.state import AgentState


def build_graph(checkpointer: AsyncPostgresSaver) -> StateGraph:
    workflow = StateGraph(AgentState)

    workflow.add_node("smart_agent", smart_agent_node)
    workflow.add_node("draft_approval", draft_approval_node)

    workflow.add_edge(START, "smart_agent")
    workflow.add_edge("smart_agent", "draft_approval")
    workflow.add_edge("draft_approval", END)

    return workflow.compile(checkpointer=checkpointer)


async def build_checkpointer(psycopg_url: str):
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(
        conninfo=psycopg_url,
        max_size=20,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
        },
    )
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()
    return checkpointer, pool