# Maria's TV Mounting — AI Lead Qualifier

A 24/7 conversational agent for a TV mounting business ("The Hangmaster",
Perth — service area Yanchep to Mandurah). It answers Meta ad leads instantly,
qualifies them (TV size, suburb, bracket), computes exact quotes from a
deterministic pricing engine, pulls the lead's details into Postgres, hands the
reply to Maria for approval in Draft Mode, and escalates anyone ready to book
to Maria.

**It does not book appointments.** That's deliberate — see [CLAUDE.md](CLAUDE.md).

## Architecture

```
Customer ──► POST /chat ──► input rails ──► smart_agent_node ──► draft_approval_node ──► END
                   │              │                                        │
                   │              │                 pricing_engine         │  Draft Mode:
                   │              │                 (exact quote)          │  interrupt() waits
                   │              │                 SQLAlchemy → leads     │  for Maria's approval
                   │              └── output rails ◄───────────────────────┘
                   │                                                          │
                   └── GET /chat/{id}/poll ◄─── approved message ────────────┘
                              (chat widget polls until the draft is approved)
```

- `smart_agent_node` runs the model once with structured `AgentAction` output,
  computes an exact quote via the deterministic `pricing_engine` when the TV
  sizes are known, extracts lead data, and upserts to Postgres.
- `draft_approval_node` pauses the graph in Draft Mode and waits for Maria to
  approve or edit the draft in her dashboard. Only the approved message ever
  reaches the customer.
- Every LLM call goes through LiteLLM, which fails over from Groq to `gpt-4o-mini`.
- Every graph execution is traced to LangSmith.
- Follow-up engine (APScheduler) nudges silent leads F1 (+24h), F2 (+3d), F3 (+7d),
  quiet hours 8am–8pm AWST.

## Setup

Requires [uv](https://docs.astral.sh/uv/), Node 18+, and a PostgreSQL database.

```bash
# 1. Configure the backend once
cd backend
uv venv --python 3.12
uv pip install -r requirements.txt
cp .env.example .env          # fill in GROQ_API_KEY and/or OPENAI_API_KEY

# 2. Start PostgreSQL, backend, frontend and a Cloudflare quick tunnel
cd ..
python3 start.py
```

`start.py` starts PostgreSQL with [docker-compose.yml](./docker-compose.yml).
The database is stored in the named `maria-postgres-data` Docker volume and is
not deleted when the application is stopped. Start Docker before running it.
Meta webhook registration is automatic when all `META_*` values are configured;
otherwise the local chat widget and tunnel still start.

Tables and the LangGraph checkpoint schema are created on first startup.

## API

### `POST /chat`

```json
{ "session_id": "uuid-from-the-client", "message": "how much for a 65 inch?" }
```

```json
{
  "reply": "",
  "needs_human_handoff": false,
  "session_id": "uuid-from-the-client",
  "blocked": false,
  "is_paused": true
}
```

`session_id` is the LangGraph `thread_id` — reuse it for the whole conversation or
you lose the history. `blocked: true` means a guardrail intercepted the turn.
`is_paused: true` means the turn is paused waiting for Maria's approval in
Draft Mode — `reply` is empty because the customer receives NOTHING until Maria
approves the draft.

### `GET /chat/{session_id}/poll`

The chat widget's public poll. Returns the transcript plus `is_paused`,
`draft_reply`, and `needs_human`. The widget polls (3s) until `is_paused` flips
to `false`, then renders the approved message — the first and only reply the
customer sees that turn.

```json
{
  "session_id": "uuid-from-the-client",
  "messages": [{ "role": "customer", "content": "how much for a 65 inch?" }],
  "is_paused": true,
  "draft_reply": "A 65\" mount is usually $100-$150...",
  "needs_human": false
}
```

### Maria's dashboard (all gated by `DASHBOARD_TOKEN`, fail-closed)

- `GET /leads` — raw lead rows, newest activity first.
- `GET /conversations` — every conversation plus headline counts.
- `GET /conversations/{id}/messages` — full transcript, `draft_reply`, `is_paused`.
- `POST /conversations/{id}/approve` — approve/edit the AI draft; resumes the graph.
- `POST /conversations/{id}/handled` — tick a lead off (or back onto) the queue.
- `DELETE /conversations` — admin: wipe leads and checkpoint state.

### `GET /health`

Liveness probe for Render.

## Deployment (Render)

Backend — Web Service, root directory `backend`:

- Build: `pip install uv && uv pip install --system -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Attach a Render PostgreSQL instance; it injects `DATABASE_URL` automatically.
- Set `CORS_ORIGINS` to the deployed frontend URL.

Frontend — Static Site, root directory `frontend`:

- Build: `npm install && npm run build`
- Publish directory: `dist`
- Set `VITE_API_BASE_URL` to the backend's URL.

## Project status

Built: qualification graph, guardrails, deterministic pricing engine, lead
extraction, Postgres persistence, LangSmith tracing, draft-approval dashboard,
web chat UI with polling, follow-up engine.

Not built yet: `/meta-webhook` for Messenger/Instagram ingest, and sending the
approved draft to a real Meta thread (the web chat widget delivers it today via
polling).