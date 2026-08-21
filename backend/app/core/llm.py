"""LLM gateway. Everything that talks to a model goes through here.

Two entry points, deliberately different in shape:

``get_chat_model()``
    A LangChain chat model for the conversational nodes, backed by a LiteLLM
    ``Router`` so a Groq rate-limit or outage fails over to OpenAI without the
    graph knowing anything happened.

``extract_structured()``
    One-shot structured extraction. This deliberately does NOT use LangChain's
    ``with_structured_output``. That path needs the underlying chat class to
    expose reliable tool-calling, and ChatLiteLLM's support for it varies by
    package version and by downstream provider — Groq's JSON-schema coverage in
    particular is partial. Calling LiteLLM directly with ``response_format`` and
    validating the JSON ourselves is the version-stable option, and extraction
    is a single call with no conversation to manage, so we give up nothing.
"""

import logging
from functools import lru_cache
from typing import Any, TypeVar

import litellm
from litellm import Router
from langsmith.run_helpers import traceable
from pydantic import BaseModel, ValidationError

from app.core.config import settings

logger = logging.getLogger(__name__)

# Router "model group" names. The graph refers to these, never to a concrete
# provider/model string — that's what makes failover invisible upstream.
CHAT_GROUP = "maria-chat"
CHAT_FALLBACK_GROUP_2 = "maria-chat-fallback-2"
CHAT_FALLBACK_GROUP = "maria-chat-fallback"
EXTRACT_GROUP = "maria-extract"
EXTRACT_FALLBACK_GROUP = "maria-extract-fallback"

# Drop LiteLLM's provider-key preflight. It rejects a call when the key for the
# *primary* model is missing, which defeats the point of having a fallback.
litellm.drop_params = True

T = TypeVar("T", bound=BaseModel)


@lru_cache
def get_router() -> Router:
    """Build the shared LiteLLM router.

    Cached: the router holds connection state and per-deployment cooldown
    tracking, so rebuilding it per request would throw away the knowledge that
    Groq is currently rate-limiting us.
    """
    common = {
        "timeout": settings.request_timeout,
    }

    model_list: list[dict[str, Any]] = [
        {
            "model_name": CHAT_GROUP,
            "litellm_params": {"model": settings.primary_model, **common},
        },
        {
            # Second chat fallback: same provider as primary, so a single model
            # outage (or model-level rate limit) stays inside Groq.
            "model_name": CHAT_FALLBACK_GROUP_2,
            "litellm_params": {"model": settings.secondary_fallback_model, **common},
        },
        {
            "model_name": CHAT_FALLBACK_GROUP,
            "litellm_params": {"model": settings.fallback_model, **common},
        },
        {
            # Extraction gets its own group so it can point at a model with solid
            # JSON-schema support independently of whatever the chat path uses.
            "model_name": EXTRACT_GROUP,
            "litellm_params": {"model": settings.extraction_model, **common},
        },
        {
            "model_name": EXTRACT_FALLBACK_GROUP,
            "litellm_params": {"model": settings.extraction_fallback_model, **common},
        },
    ]

    return Router(
        model_list=model_list,
        # Chat: primary -> gpt-oss-120b (Groq) -> OpenAI.
        # Extraction: primary -> gpt-oss-120b (Groq) -> OpenAI. Extraction used
        # to have no fallback at all, which is what turned a rate-limited model
        # into the "ask the suburb again forever" loop.
        fallbacks=[
            {CHAT_GROUP: [CHAT_FALLBACK_GROUP_2, CHAT_FALLBACK_GROUP]},
            {EXTRACT_GROUP: [EXTRACT_FALLBACK_GROUP, CHAT_FALLBACK_GROUP]},
        ],
        num_retries=settings.max_retries,
        # Retry the *same* deployment on transient 429/5xx before failing the
        # group over. Without this a single blip burns the fallback.
        retry_after=1,
        allowed_fails=3,
        cooldown_time=30,
    )


@lru_cache
def get_chat_model():
    """LangChain chat model for conversational nodes.

    ``ChatLiteLLMRouter`` wraps the router above, so LangGraph nodes get
    fallback behaviour for free. The import is guarded because this class moved
    out of ``langchain_community`` into the standalone ``langchain-litellm``
    package; both layouts are still in the wild.
    """
    try:
        from langchain_litellm import ChatLiteLLMRouter
    except ImportError:  # pragma: no cover - depends on installed version
        from langchain_community.chat_models import ChatLiteLLMRouter

    return ChatLiteLLMRouter(
        router=get_router(),
        model_name=CHAT_GROUP,
        temperature=settings.temperature,
    )

async def extract_structured(
    schema: type[T],
    messages: list[Any], # Changed type hint to Any to accept LangChain objects
) -> T | None:
    """Ask the model to fill ``schema``. Returns ``None`` if it couldn't."""
    
    # Convert LangChain messages to LiteLLM/OpenAI dict format
    litellm_messages = []
    for msg in messages:
        if hasattr(msg, "type"):
            role = msg.type
            if role == "human":
                role = "user"
            elif role == "ai":
                role = "assistant"
            litellm_messages.append({"role": role, "content": msg.content})
        elif isinstance(msg, dict):
            litellm_messages.append(msg) # Already a dict

    return await _structured_extraction(schema, litellm_messages)


@traceable(name="extract_structured", run_type="llm")
async def _structured_extraction(
    schema: type[T],
    litellm_messages: list[dict[str, Any]],
) -> T | None:
    """One raw model call plus JSON validation.

    Marked ``run_type="llm"`` so LangSmith shows it as a proper LLM span nested
    under the node that called it. The raw ``Router.acompletion`` wouldn't trace
    on its own — it's a bare LiteLLM call, not a LangChain runnable — so this is
    where the observability is added. ``schema`` lands in the inputs, which is
    what tells the two extraction calls (AgentAction vs LeadExtraction) apart.
    """
    try:
        response = await get_router().acompletion(
            model=EXTRACT_GROUP,
            messages=litellm_messages, # Pass the converted dicts
            response_format=schema,
            temperature=0,
        )
    except Exception:
        logger.exception("Structured extraction call failed")
        return None

    content = (response.choices[0].message.content or "").strip()
    if not content:
        logger.warning("Structured extraction returned empty content")
        return None

    try:
        return schema.model_validate_json(content)
    except ValidationError:
        logger.exception("Structured extraction returned unparseable JSON: %s", content[:500])
        return None