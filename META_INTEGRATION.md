# Meta Integration Guide — Connecting Messenger & Instagram to the AI Agent

This document explains exactly how Meta (Facebook Messenger + Instagram DMs) connects
to Maria's AI agent, and walks through every workflow step by step. Anyone on the team
should be able to connect a fresh Meta app by following this file top to bottom.

---

## Table of contents

1. [How it fits together (architecture)](#1-how-it-fits-together-architecture)
2. [The one identity rule](#2-the-one-identity-rule)
3. [Code map — where everything lives](#3-code-map--where-everything-lives)
4. [Environment variables](#4-environment-variables)
5. [Setup walkthrough (one time)](#5-setup-walkthrough-one-time)
6. [Workflow A — Webhook verification handshake](#workflow-a--webhook-verification-handshake-one-time-per-endpoint-change)
7. [Workflow B — Inbound customer message (Live Mode)](#workflow-b--inbound-customer-message-in-live-mode-draft_modefalse)
8. [Workflow C — Inbound customer message (Draft Mode)](#workflow-c--inbound-customer-message-in-draft-mode-draft_modetrue-default)
9. [Workflow D — Maria approves or writes a reply](#workflow-d--maria-approves-or-writes-a-reply-dashboard--meta-delivery)
10. [Workflow E — Follow-up engine (F1/F2/F3)](#workflow-e--follow-up-engine-f1f2f3)
11. [Failure workflows](#failure-workflows-what-happens-when-things-break)
12. [Events Meta sends that we ignore](#events-meta-sends-that-we-ignore)
13. [Security](#security)
14. [Operational caveats & troubleshooting](#operational-caveats--troubleshooting)

---

## 1. How it fits together (architecture)

```
Customer (Messenger / Instagram DM)
        │
        ▼
Meta servers ──HTTP POST──▶  /meta-webhook          (FastAPI endpoint, main.py)
                             │
                             ├─ signature check     (X-Hub-Signature-256 vs META_APP_SECRET)
                             ├─ parse event         (webhook.py: parse_event)
                             ├─ persist message     (messages table)
                             ├─ upsert lead         (leads table, source="meta")
                             ├─ input guardrails    (guardrails/runner.py)
                             ├─ LangGraph run       (same graph as the web widget,
                             │                       thread_id = Meta sender.id)
                             └─ output guardrails
        ◀──────────────────────────┘
        │                                    │
        │ LIVE MODE                          │ DRAFT MODE (default)
        ▼                                    ▼
Reply sent immediately                 NOTHING sent. Reply parked as
via Graph API                          draft_reply, graph paused at
(messenger.py: send_meta_message)      draft_approval until Maria
                                       approves on the dashboard.
                                       Delivery happens from /approve
                                       or /send — never from the webhook.
```

The exact same LangGraph agent powers both channels:

| Channel | Entry point | What differs |
|---|---|---|
| Website chat widget | `POST /chat` | Widget polls `GET /chat/{id}/poll` for approved replies |
| Messenger / Instagram | `POST /meta-webhook` | Replies pushed back out through the Graph API |

Leads from both channels land in the same Postgres tables and appear side by side
in Maria's dashboard, distinguished by the lead's `source` column
(`"web"` vs `"meta"`).

---

## 2. The one identity rule

**Meta's `sender.id` doubles as our `session_id`, which doubles as the LangGraph
`thread_id`.**

```
sender.id (from Meta)  =  session_id  =  leads.session_id  =  thread_id (checkpointer)
```

This one line of translation happens in the webhook handler. Because the IDs match:

- The graph automatically loads the conversation history for that customer.
- The lead row and durable transcript are keyed by the same value.
- Maria's dashboard needs zero changes — a Meta conversation looks identical to a
  web-widget conversation.
- When we want to send something back, we pass the same value as the Graph API
  `recipient.id`.

Do not invent a second identifier anywhere.

---

## 3. Code map — where everything lives

| File | Responsibility |
|---|---|
| `backend/app/meta/webhook.py` | Signature validation, event parsing, running one conversational turn |
| `backend/app/meta/messenger.py` | The **only** outbound module: sends messages + fetches profile names via the Graph API (pinned `v21.0`) |
| `backend/app/main.py` | `GET/POST /meta-webhook` endpoints; `/approve` and `/send` deliver approved text to Meta leads |
| `backend/app/core/config.py` | `META_VERIFY_TOKEN`, `META_PAGE_ACCESS_TOKEN`, `META_APP_SECRET` settings |
| `backend/app/scheduler/tasks.py` | Follow-up engine — sends F1/F2/F3 nudges through Meta |
| `backend/app/db/leads.py` | Lead upsert; resets/cancels the follow-up schedule |
| `backend/.env.example` | Template showing all required variables |

---

## 4. Environment variables

Add these to `backend/.env` (and to Render's environment settings in production):

```bash
# --- Meta Messenger / Instagram ---
# Any string YOU invent. Meta echoes it back during webhook setup;
# we only accept the handshake if it matches.
META_VERIFY_TOKEN=<your-random-string>

# Page access token issued to your Page's app (see setup walkthrough).
# Used for ALL outbound traffic: agent replies, approved drafts, follow-ups.
META_PAGE_ACCESS_TOKEN=<page-access-token>

# Optional but strongly recommended. Enables X-Hub-Signature-256 validation
# so only genuine Meta traffic reaches the agent.
META_APP_SECRET=<app-secret>
```

Behaviour when values are missing (all degrade safely, nothing crashes):

| Variable missing | Effect |
|---|---|
| `META_VERIFY_TOKEN` | Webhook verification always fails with 403 — subscription impossible. |
| `META_PAGE_ACCESS_TOKEN` | Inbound still works (lead captured, dashboard shows it) but **no outbound can be delivered**; every send logs a warning and returns False. |
| `META_APP_SECRET` | Signature check is skipped entirely (inbound accepted unvalidated). Set it before going live. |

Also relevant:

- `DRAFT_MODE=true` (default) — every reply waits for Maria's approval (Workflow C).
  `DRAFT_MODE=false` — replies go straight out (Workflow B).
- `DASHBOARD_TOKEN` — gates all dashboard endpoints including `/approve` and `/send`.
  Fails closed if unset.

---

## 5. Setup walkthrough (one time)

### Step 1 — Create the Meta app

1. Go to <https://developers.facebook.com/apps> → **Create App**.
2. Choose the **Business** app type.
3. Note down the **App Secret**: App Dashboard → **Settings → Basic** → App Secret.
   This becomes `META_APP_SECRET`.

### Step 2 — Add the Messenger product

1. In the app dashboard, **Add Product** → **Messenger** → **Set up**.
2. (For Instagram DMs also add the **Instagram** product and link the IG
   professional account. The code path is identical — IG-scoped IDs work the
   same way as page PSIDs.)

### Step 3 — Generate a Page Access Token

1. In **Messenger → Dashboard/Settings**, link the Facebook Page
   ("The Hangmaster").
2. Generate the **Page Access Token** for that page.
3. Paste it into `.env` as `META_PAGE_ACCESS_TOKEN`.
4. ⚠️ Tokens issued from your own account expire when you change your password /
   log out of sessions. For production use a **long-lived / System User token**
   via Meta Business Suite so the bot doesn't die silently one day.

### Step 4 — Deploy the backend publicly

Meta must be able to reach the webhook over HTTPS. On Render.com the backend URL
will look like `https://<your-service>.onrender.com`. Confirm
`https://<host>/health` returns `{"status": "ok", "agent_ready": true}`.

### Step 5 — Point Meta at the webhook

In **Messenger → Settings → Webhooks**:

| Field | Value |
|---|---|
| Callback URL | `https://<your-host>/meta-webhook` |
| Verify token | Exactly the string in `META_VERIFY_TOKEN` |

Click **Verify and save**. Meta performs the handshake described in
[Workflow A](#workflow-a--webhook-verification-handshake-one-time-per-endpoint-change).
If you get "Couldn't validate the callback", see troubleshooting below.

### Step 6 — Subscribe to webhook fields

On the same page, under **Webhook fields**, subscribe to:

- ✅ `messages` (required — inbound texts)
- ✅ `messaging_postbacks` (required if you later add Get Started buttons /
  persistent menu — postback payloads are already handled by the code)

### Step 7 — Subscribe the app to the Page

In **Messenger → Settings**, under *Access tokens / Subscribed fields*, ensure
the app/page subscription is active (**Select a Page** and confirm). Without this
step Meta will not forward page messages even though verification succeeded.

### Step 8 — Test end-to-end

1. Message the Page from a personal Facebook account ("Hi, how much for a 65 inch TV?").
2. Watch the backend logs — you should see the inbound turn being processed.
3. Check Maria's dashboard: a new conversation appears with `source = meta`,
   showing the sender's real display name (fetched best-effort from their profile).
4. Depending on `DRAFT_MODE`, either the reply arrives instantly in Messenger, or
   it waits in the dashboard for approval (Workflow C).

---

## Workflow A — Webhook verification handshake (one-time per endpoint change)

When you save the webhook config (or change its URL), Meta calls:

```http
GET /meta-webhook?hub.mode=subscribe&hub.verify_token=<token>&hub.challenge=<random>
```

Server behaviour (`main.py: meta_webhook_verify`):

1. Requires `hub.mode == "subscribe"` **and** `hub.verify_token` equal to
   `settings.META_VERIFY_TOKEN` (constant-time comparison).
2. On match: echoes `hub.challenge` back verbatim as plain text → Meta saves the
   subscription.
3. On mismatch: **403 Forbidden**, so a stranger cannot point Meta's traffic at
   their own server.

> FastAPI quirk worth knowing: the dotted query params (`hub.mode` etc.) are bound
> with explicit `Query(alias=...)` aliases. Don't rename those parameters.

---

## Workflow B — Inbound customer message in Live Mode (`DRAFT_MODE=false`)

Triggered every time a customer texts the Page or the IG account.

1. **Delivery** — Meta POSTs the payload to `POST /meta-webhook` with an
   `X-Hub-Signature-256` header:
   ```json
   {
     "object": "page",
     "entry": [{
       "id": "<page-id>",
       "messaging": [{
         "sender": { "id": "<PSID>" },
         "recipient": { "id": "<page-id>" },
         "message": { "mid": "...", "text": "how much to mount a 65 inch tv?" }
       }]
     }]
   }
   ```
2. **Signature check** (`webhook.py: validate_signature`) — HMAC-SHA256 of the raw
   body with `META_APP_SECRET` compared to the header. Fail closed.
3. **Parse** (`webhook.py: parse_event`) — extracts `(session_id, text)` from each
   messaging event; skips anything without text (see
   [ignored events](#events-meta-sends-that-we-ignore)). Postback payloads are
   treated as text.
4. **Persist first** — the customer's words go into the `messages` table before
   anything else can fail.
5. **Pre-seed the lead** — upserted with `source="meta"` so the agent node's later
   upsert keeps the lead in the Meta bucket instead of defaulting to `"web"`.
   Every customer message also resets the follow-up schedule to F1 (+24h).
6. **Profile name** — best-effort `GET /{psid}?fields=name` on the Graph API to
   resolve the customer's display name onto the lead. Never blocks the turn; on
   any error the dashboard shows the generic fallback.
7. **Input guardrails** — screened before the model ever sees it. Blocked input →
   replacement message stored + sent to the customer, lead flagged
   `needs_human=True`, turn ends.
8. **Agent run** — the same LangGraph graph used by `/chat` runs with
   `thread_id = sender.id` and `channel=meta` metadata/tags (searchable in
   LangSmith). Inside: structured extraction (`AgentAction`), deterministic quote
   from `pricing_engine.py` when TV sizes are known, lead upsert to Postgres.
9. **Output guardrails** — the drafted reply is screened; a violation rewrites it
   to the safe replacement and flags the lead for Maria.
10. **Deliver** — `messenger.py: send_meta_message` POSTs to
    `https://graph.facebook.com/v21.0/me/messages`:
    ```json
    { "recipient": {"id": "<PSID>"}, "message": {"text": "<reply>"} }
    ```
11. **Record** — the delivered reply is appended to the `messages` transcript.

---

## Workflow C — Inbound customer message in Draft Mode (`DRAFT_MODE=true`, default)

Steps 1–9 are identical to Workflow B. Then everything changes:

10. **The graph pauses.** `draft_approval_node` calls LangGraph's `interrupt()`;
    the reply sits in graph state as `draft_reply` and the thread checkpoint stays
    paused.
11. **The customer receives ABSOLUTELY NOTHING from the webhook.** No placeholder,
    no "let me check", no auto-acknowledgement. Silence by design — hard rule #5
    in `CLAUDE.md`: an unapproved message must never reach the customer. (Unlike
    the web widget there isn't even a typing cue.)
12. The lead row carries `needs_human=True` (Draft Mode latches this on), so the
    conversation appears on Maria's attention queue.
13. From here the flow continues as **Workflow D**.

---

## Workflow D — Maria approves or writes a reply (dashboard → Meta delivery)

Two endpoints, both gated by `DASHBOARD_TOKEN` (header `x-dashboard-token`),
both check `lead.source == "meta"` and deliver straight to the Messenger/IG thread:

### Approve a draft — `POST /conversations/{session_id}/approve`

Body: `{"approved_message": "<text she wants sent>"}`

1. Verifies the thread really is paused at `draft_approval` (else 400).
2. Blank approval = Maria rejected the draft → graph resumed, nothing sent, nothing
   recorded.
3. Non-blank: `Command(resume={"approved_message": ...})` restarts the graph; the
   approved text is appended to the transcript **as the reply that actually went
   out**.
4. Because the lead's source is `"meta"` → `send_meta_message()` delivers it to the
   customer's thread. (Web-widget leads keep using the poll endpoint instead.)

### Write her own message — `POST /conversations/{session_id}/send`

Body: `{"message": "<text>"}`

- Works on **any** conversation, paused or not.
- If paused at draft approval, her message also becomes the approved reply so the
  interrupt clears cleanly.
- Persisted to the transcript and delivered to Meta threads exactly like above.

> Neither endpoint books appointments — scheduling is always Maria's job.

---

## Workflow E — Follow-up engine (F1/F2/F3)

Silent Meta leads get chased automatically. Runs inside APScheduler
(`scheduler/engine.py` → `tasks.py: process_follow_ups`).

### Selection rules — a lead is followed up only when ALL of these hold

| Rule | Why |
|---|---|
| `source == "meta"` | The widget has no outbound channel; Meta is the only place a nudge can actually arrive. |
| `handled == false` | Not ticked off Maria's queue. |
| `needs_human == false` | Maria is actively engaged — never auto-message over her head. |
| `next_follow_up_at <= now` | The wait has elapsed. |
| `follow_up_count < 3` | Hard cap of three follow-ups. |
| Current time within **8:00 – 20:00 AWST** | Perth quiet hours; outside them the whole run is skipped. |

### Cadence

Every inbound customer message resets the sequence (in `db/leads.py`: count → 0,
`next_follow_up_at = now + 24h`). If the customer then goes quiet:

| Stage | Timing | Message style |
|---|---|---|
| **F1** | +24 hours | Soft nudge asking for the TV size so an exact price can be given |
| **F2** | +2 days after F1 | Value message (lifetime workmanship guarantee, police-cleared techs) |
| **F3** | +4 days after F2 | Final close — door left open, no more chasing |

After F3: `status = "DECLINED"`, `next_follow_up_at = None` — the sequence stops.

### Delivery & bookkeeping

- Sent through the same `send_meta_message()` as everything else.
- **A failed send does NOT advance the counter** — the stage retries on the next
  scheduler tick rather than burning the sequence on a message that never went out.
- Any `needs_human=True` escalation cancels the pending follow-up
  (`next_follow_up_at = None`) while Maria handles the lead.

---

## Failure workflows — what happens when things break

| Failure | Customer sees | Lead state |
|---|---|---|
| Input rail blocked the message | Safe replacement message | `needs_human=True`, reason noted on the lead |
| LLM outage / rate limit escaped the node's own fallback (`graph.ainvoke` raised) | **Nothing** — never a canned apology | Escalated: `needs_human=True`, sits on Maria's queue |
| Agent produced an empty reply (outage path inside the node) | Nothing | Already escalated via the node |
| Output rail rewrote the reply | Rewritten safe reply | Flagged `needs_human=True` |
| Graph send to Meta failed | Nothing in Messenger; warning logged | Lead still exists; reply is in the dashboard transcript |
| Follow-up send failed | Nothing | Sequence not advanced; retried next tick |
| Invalid webhook signature | n/a — request rejected 403 | n/a |

Design principle across all of these: **the customer never receives a message that
wasn't meant for them, and a broken pipeline loses the lead, not the customer.**

---

## Events Meta sends that we ignore

`parse_event()` deliberately ignores anything that isn't a human typing:

- `message.is_echo = true` — echoes of messages **we** sent (prevents loops).
- `delivery` / `read` receipts.
- `account_linking` events.
- Messages with no text — photos, stickers, attachments (a lead with no words gets
  no agent turn).
- Any event without a `sender.id`.

Postback button taps **are** handled: the postback payload string is fed to the
agent like a normal text message.

---

## Security

1. **Webhook signature** — when `META_APP_SECRET` is set, every POST is validated
   with HMAC-SHA256 (`X-Hub-Signature-256`) over the raw body using a
   constant-time comparison. Missing/mismatched signature ⇒ 403. No secret set ⇒
   check skipped (fine for local dev, not for production).
2. **Verify token** — prevents strangers subscribing their own endpoints during
   the handshake (Workflow A).
3. **Fail closed** — unset secrets disable features (verification, sends);
   they never open the system up.
4. **Tokens live only in env vars** — never committed; `.env` is git-ignored.

---

## Operational caveats & troubleshooting

### Meta's 24-hour messaging window (policy, not code)

Messenger only allows free-form messages within 24 hours of the customer's last
message. Our follow-ups (F1 +24h, F2 +3d, F3 +7d) fall **outside** that window, so
for production you should register for Meta's **Human Agent** message tag (requires
app review) and attach it to follow-up sends, or expect Meta to reject the older
nudges. The current `send_meta_message` sends plain text with no tag — flag this
during go-live.

### Token expiry

User-generated Page tokens die when the issuing account changes credentials. If
replies suddenly stop but inbound still shows on the dashboard, regenerate the
token (better: switch to a Business Manager System User token up front).

### Troubleshooting quick reference

| Symptom | Likely cause | Fix |
|---|---|---|
| "Couldn't validate callback URL" during setup | Verify token mismatch, or `/meta-webhook` unreachable | Compare `META_VERIFY_TOKEN`; hit `/health` from the public internet |
| Messages arrive but nothing is ever sent back | Missing/expired `META_PAGE_ACCESS_TOKEN` | Regenerate token; check logs for "not configured" warnings |
| 403 on every webhook POST | Wrong `META_APP_SECRET` after rotation | Re-copy the App Secret from Settings → Basic |
| Conversation shows in dashboard with no name | Profile lookup failed (no token or Graph error) | Harmless by design; resolves once token is valid |
| Duplicate replies | App subscribed twice / two apps on one Page | Check subscriptions in the Meta dashboard |
| Draft approved but customer got nothing | Lead `source` wasn't `"meta"` (e.g. created via widget first) | Approval only auto-delivers for `source == "meta"`; resend manually via `/send` |

### Quick smoke test without Meta

You can exercise the same turn logic locally by simulating a webhook:

```bash
curl -X POST http://localhost:8000/meta-webhook \
  -H "Content-Type: application/json" \
  -d '{
    "object": "page",
    "entry": [{"id":"p1","messaging":[
      {"sender":{"id":"TEST_PSID_123"},
       "recipient":{"id":"page"},
       "message":{"mid":"m1","text":"how much for a 65 inch TV?"}
    }]}]
  }'
```

(With `META_APP_SECRET` set this returns 403 — expected; clear the secret locally
or compute a valid signature.)

Then inspect the dashboard and the `leads` / `messages` tables for
`session_id = TEST_PSID_123`.
