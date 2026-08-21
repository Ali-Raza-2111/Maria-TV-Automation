"""Application settings.

Importing this module has a deliberate side effect: it exports the LangSmith
tracing variables into ``os.environ``. LangChain's tracer reads tracing config
from the environment at call time rather than from any object we could pass in,
so the variables must be present before the first LangGraph/LangChain import
does its work. ``app.main`` imports this module first for that reason.
"""

import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- LLM providers -------------------------------------------------
    groq_api_key: str = ""
    openai_api_key: str = ""

    # LiteLLM-style "provider/model" identifiers. Kept in settings so a
    # deprecated Groq model can be swapped without touching graph code.
    primary_model: str = "groq/llama-3.3-70b-versatile"
    fallback_model: str = "openai/gpt-4o-mini"

    # Second rung of the fallback chain, on the primary provider. When the
    # primary model is rate-limited or down, try this before leaving Groq
    # entirely. NOTE the model id keeps Groq's own "openai/" prefix.
    secondary_fallback_model: str = "groq/openai/gpt-oss-120b"

    # The extraction node needs reliable structured output, not speed. Groq's
    # llama-3.3 emits string-typed values for JSON-schema (e.g. "[67]" for an
    # int field) and its schema validation rejects them, so extraction must
    # point at a model with native JSON-schema support — gpt-oss-120b.
    extraction_model: str = "groq/openai/gpt-oss-120b"
    extraction_fallback_model: str = "groq/openai/gpt-oss-20b"

    temperature: float = 0.3
    request_timeout: int = 30
    max_retries: int = 2

    # --- Database ------------------------------------------------------
    database_url: str = "postgresql://postgres:postgres@localhost:5432/maria_tv"

    # --- LangSmith -----------------------------------------------------
    langchain_tracing_v2: bool = False
    langchain_api_key: str = ""
    langchain_project: str = "maria-tv-mounting"
    langchain_endpoint: str = "https://api.smith.langchain.com"

    # --- App -----------------------------------------------------------
    cors_origins: str = "http://localhost:5173"

    # Gate on the dashboard endpoints, which return customers' phone numbers.
    # Deliberately empty by default and deliberately fail-closed: an unset token
    # disables those routes entirely rather than opening them. A forgotten
    # variable then costs Maria a dashboard, not every lead's phone number.
    dashboard_token: str = ""

    # Phase 1 vs Phase 2 toggle for draft mode / approval interrupt
    draft_mode: bool = True

    # --- Meta Messenger / Instagram --------------------------------------
    # Webhook verify token: any string you invent. Meta echoes it back in the
    # hub.challenge handshake, and we only proceed if it matches.
    meta_verify_token: str = ""

    # Page access token issued to your page's app. The webhook uses it to send
    # replies (and the follow-up engine uses it for F1/F2/F3) via the Graph API.
    meta_page_access_token: str = ""

    # Optional app secret. When set, inbound webhooks are validated against the
    # X-Hub-Signature-256 header, so only real Meta traffic reaches the graph.
    meta_app_secret: str = ""


    @property
    def cors_origin_list(self) -> list[str]:
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        # "*" embeds the chat widget on any storefront (e.g. Shopify themes),
        # where the origin is whatever domain the store runs on.
        if "*" in origins:
            return ["*"]
        return origins

    @property
    def psycopg_url(self) -> str:
        """DSN for psycopg (LangGraph's checkpointer), not SQLAlchemy.

        Render hands out ``postgres://`` URLs and psycopg wants
        ``postgresql://``.
        """
        url = self.database_url
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        return url

    @property
    def sqlalchemy_url(self) -> str:
        """DSN for SQLAlchemy, which needs the driver named explicitly.

        A bare ``postgresql://`` makes SQLAlchemy reach for psycopg2, but this
        project installs psycopg 3 — so the dialect has to say ``+psycopg``.
        LangGraph's checkpointer talks to psycopg directly and wants the bare
        form, which is why these are two properties and not one.
        """
        return self.psycopg_url.replace(
            "postgresql://", "postgresql+psycopg://", 1
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def configure_langsmith(settings: Settings) -> None:
    """Push tracing config into the environment for LangChain to pick up.

    Called once at import time below. Safe to call again; it only overwrites
    what it owns.
    """
    if settings.langchain_tracing_v2 and settings.langchain_api_key:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = settings.langchain_api_key
        os.environ["LANGCHAIN_PROJECT"] = settings.langchain_project
        os.environ["LANGCHAIN_ENDPOINT"] = settings.langchain_endpoint
    else:
        # Explicitly off, so a stale shell variable can't silently enable
        # tracing (and start shipping customer messages to LangSmith) in an
        # environment that didn't ask for it.
        os.environ["LANGCHAIN_TRACING_V2"] = "false"

    # LiteLLM reads provider keys from the environment.
    if settings.groq_api_key:
        os.environ["GROQ_API_KEY"] = settings.groq_api_key
    if settings.openai_api_key:
        os.environ["OPENAI_API_KEY"] = settings.openai_api_key


settings = get_settings()
configure_langsmith(settings)
