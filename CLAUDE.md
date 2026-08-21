# Maria's TV Mounting — AI Lead Qualifier

A 24/7 conversational AI agent for a TV mounting business ("The Hangmaster",
Perth — service area Yanchep to Mandurah). It answers Meta ad leads instantly,
qualifies them (TV size, suburb, bracket), computes exact quotes from a
deterministic pricing engine, persists lead data to Postgres, hands the reply to
Maria for approval in Draft Mode, and escalates to Maria when a customer is ready
to book.

**It does not book appointments.** That's deliberate. Scheduling is always Maria's
job; a booking request routes to her, never to a calendar write.

## Hard rules (do not violate these in any code or prompt)

1. **The agent NEVER books appointments.** No calendar writes, no scheduling
   tools, no "you're confirmed for Tuesday." A booking request sets
   `needs_human_handoff=True` and hands off to Maria. Maria books manually.
2. **The LLM never invents a price.** Exact prices come from exactly one place:
   `agent/pricing_engine.py`. It's deterministic:
   - TV installation bands: ≤64" = **$199**, 65–89" = **$299**, ≥90" = **$599**
   - Brackets (if needed): ≤85" = **$110**, >85" = **$195**
   - 10% multi-TV discount when 2+ TVs; minimum callout $145
   - All AUD, GST included
   The output guardrail blocks any lone price that is **not** the engine's
   itemised `Total Estimate: $X (GST Included)` format, so a model that starts
   inventing figures gets its reply replaced.
3. **Never invent services.** If it isn't TV mounting (as priced above), the
   agent does not offer it. No cable runs, no electrical work, no furniture
   assembly. Off-scope requests are declined and, where relevant, handed off.
4. **Lead data is extracted with structured output, not tool calls.** The LLM
   fills a Pydantic model (`LeadExtraction` / `AgentAction`); our own code writes
   to Postgres. Do not give the model a `save_lead` tool.
5. **In Draft Mode the customer never receives an unapproved reply — and nothing
   else either.** No placeholder, no "thanks, let me check" auto-message: the
   turn pauses silently, the customer sees nothing (a typing cue only on the
   widget), and the reply is sent only when Maria approves/edits it. Only the
   approved message enters the transcript and reaches the customer.

## Stack

| Layer | Choice |
|---|---|
| API | FastAPI |
| Agent | LangGraph `StateGraph` + `AsyncPostgresSaver` checkpointer |
| LLM gateway | LiteLLM `Router` (Groq → `openai/gpt-4o-mini` fallback) |
| Structured output | Direct LiteLLM `acompletion` with `response_format`, validated with Pydantic |
| Safety | Guardrails at the API boundary (deterministic regex + NeMo self-check rails) |
| Tracing | LangSmith (enabled via env vars at `core.config` import) |
| DB | PostgreSQL + SQLAlchemy (leads) and the LangGraph checkpoint schema |
| Follow-ups | APScheduler (F1/F2/F3 cadence, 8am–8pm AWST quiet hours) |
| Frontend | React + Vite (chat widget + Maria's dashboard) |
| Hosting | Render.com |

## Layout

```
backend/
  app/
    main.py              FastAPI app, /chat, /chat/{id}/poll, dashboard endpoints
    core/
      config.py          pydantic-settings; sets LangSmith env vars on import
      llm.py             LiteLLM Router + extract_structured (structured output)
    db/
      database.py        engine, SessionLocal, get_db
      models.py          SQLAlchemy models (Lead)
      leads.py           upsert/list/stats/delete + the null-merge rule
    agent/
      state.py           AgentState TypedDict (single source — do not redefine)
      schemas.py         Pydantic models: LeadExtraction, AgentAction, API DTOs
      prompts.py         SMART_AGENT_SYSTEM_PROMPT (single source of truth)
      pricing_engine.py  deterministic quote calculator
      nodes.py           smart_agent_node, draft_approval_node
      graph.py           StateGraph assembly + AsyncPostgresSaver checkpointer
    guardrails/
      runner.py          boundary rails (deterministic layer 1 + NeMo layer 2)
      config/            config.yml, prompts.yml, rails.co, rules.co
    scheduler/
      engine.py          APScheduler wiring
      tasks.py           process_follow_ups / send_follow_up
  tests/
    test_smoke.py        runs with no API keys, no DB, no network
frontend/
  src/
    api.js               fetch wrapper + pollConversation
    App.jsx              routes: chat widget + dashboard
    components/ChatBot.jsx    customer chat widget (polls for approved drafts)
    components/Dashboard.jsx  Maria's dashboard (draft approval UI)
```

## Graph shape

```
START → smart_agent_node → draft_approval_node → END
```

- `smart_agent_node` runs the model once with `AgentAction` structured output,
  computes an exact quote via `pricing_engine` when TV sizes are known, extracts
  lead data, and upserts to Postgres.
- `draft_approval_node` **interrupts** in Draft Mode: `interrupt()` pauses the
  graph and raises the draft for Maria's dashboard. The `/approve` endpoint
  resumes with `Command(resume={"approved_message": ...})`, and only that
  approved message is appended to the transcript. In live mode (`DRAFT_MODE`),
  the node is a no-op and the reply is appended by `smart_agent_node` directly.

## State

- `messages` — `Annotated[list, add_messages]`
- `session_id` — the LangGraph `thread_id`, passed in the input every turn
- `needs_human` — `bool`
- `conversation_stage` — `str`
- `extracted_lead_data` — dict populated by the extraction call
- `draft_reply` — the pending reply in Draft Mode (not in `messages` until approved)

## Draft Mode flow (Phase 1)

1. Customer sends a message → `POST /chat`. Input rails → graph → paused at
   `draft_approval`. The customer receives **nothing** — no placeholder, no
   auto-reply (`reply: ""`, `is_paused: true`). The Meta webhook sends nothing
   either. A typing cue (widget only) is the sole indication the bot is working.
2. The lead row is upserted with `needs_human=True` (Draft Mode keeps every
   conversation on Maria's queue).
3. Maria opens the conversation in the dashboard, reads the transcript, sees
   `draft_reply`, edits if needed, and approves via `POST /conversations/{id}/approve`
   (or writes her own via `POST /conversations/{id}/send`).
4. The approved message is appended to the transcript and delivered (Meta
   threads by the endpoint). The customer's widget polls `GET /chat/{id}/poll`
   (3s) until `is_paused` flips to `false`, then renders the approved message —
   the first and only reply the customer sees that turn.

## Conventions

- **Prompts live in `agent/prompts.py`.** Never inline a system prompt in a node.
- **Pricing lives in `agent/pricing_engine.py`**, the one allowed source of exact
  figures. Guardrails trust its `Total Estimate:` format and nothing else.
- **`session_id` from the API is the LangGraph `thread_id`.** One line of
  translation, in the endpoint. Don't invent a second identifier.
- **Guardrails wrap the boundary, not the nodes.** Input is screened in the
  endpoint before the graph runs; output is screened after. Deterministic layer
  first (free, cannot regress), NeMo self-check second, degrading to layer 1 on
  any failure so a rail outage never takes down the endpoint.
- **Lead merge rule:** a new value only overwrites an existing one when it's
  non-empty. Nulls and blank strings never clobber — an extraction that forgets
  a phone number must not erase it. `needs_human` latches on.
- **`AgentState` is defined once, in `agent/state.py`.** `graph.py` imports it.
- **Follow-up engine:** F1 (+24h), F2 (+3d), F3 (+7d), then the lead is marked
  `DECLINED`. Skipped outside 8am–8pm AWST, for handled leads, and for leads
  Maria is actively engaged with. The Meta send is currently a stub.
- All DB writes go through a SQLAlchemy session; no raw SQL in nodes.
- Secrets only via env vars — never commit a populated `.env`.

## Commands

```bash
# backend  (uv is the package manager — don't mix in bare pip)
cd backend
uv venv --python 3.12
uv pip install -r requirements.txt
cp .env.example .env          # then fill in keys
uv run uvicorn app.main:app --reload --port 8000

# tests (no keys, DB, or network required)
uv pip install pytest pytest-asyncio
uv run python -m pytest

# frontend
cd frontend
npm install
npm run dev                   # proxies /api → localhost:8000
```

## Environment

```
GROQ_API_KEY=
OPENAI_API_KEY=               # fallback model
DATABASE_URL=postgresql://...
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=
LANGCHAIN_PROJECT=maria-tv-mounting
DRAFT_MODE=true               # false = replies go straight out (no approval)
DASHBOARD_TOKEN=              # gates all dashboard endpoints; fails closed
CORS_ORIGINS=http://localhost:5173
```

## Not built yet

- Nothing here right now. `/meta-webhook` (verify + ingest), approved-draft
  delivery to real Meta threads, and the follow-up engine's Meta send are all
  implemented in `app/meta/` (see `messenger.py` and `webhook.py`).
