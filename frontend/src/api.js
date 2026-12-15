/**
 * Backend client.
 *
 * In dev, requests go to /api/* and Vite proxies them to the FastAPI server
 * (see vite.config.js). In production, set VITE_API_BASE_URL to the deployed
 * backend origin.
 */

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api'

// WARNING: In production, this should be injected via environment variables 
// (e.g. import.meta.env.VITE_DASHBOARD_TOKEN) or fetched from a secure login.
const DASHBOARD_TOKEN = 'AliceInWonderland123'  // Replace with a secure token in production; 

/** A session_id doubles as the LangGraph thread_id, so it must survive reloads. */
export function createSessionId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  // Older Safari / non-secure contexts.
  return `sess-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/**
 * @returns {Promise<{reply: string, needs_human_handoff: boolean, session_id: string, blocked: boolean}>}
 */
export async function sendMessage({ sessionId, message, signal }) {
  let response
  try {
    response = await fetch(`${BASE_URL}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, message }),
      signal,
    })
  } catch (err) {
    if (err.name === 'AbortError') throw err
    throw new ApiError('Could not reach the server. Check your connection.', 0)
  }

  if (!response.ok) {
    // FastAPI puts validation and HTTPException details under `detail`.
    let detail = `Request failed (${response.status})`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
    } catch {
      // Non-JSON error body — keep the status-code message.
    }
    throw new ApiError(detail, response.status)
  }

  return response.json()
}

// --- Dashboard API Calls ---

export async function getConversations() {
  const res = await fetch(`${BASE_URL}/conversations`, {
    headers: { 'x-dashboard-token': DASHBOARD_TOKEN }
  });
  if (!res.ok) throw new Error('Failed to fetch conversations');
  return res.json();
}

export async function getConversationMessages(sessionId) {
  const res = await fetch(`${BASE_URL}/conversations/${sessionId}/messages`, {
    headers: { 'x-dashboard-token': DASHBOARD_TOKEN }
  });
  if (!res.ok) throw new Error('Failed to fetch messages');
  return res.json();
}

export async function setConversationHandled(sessionId, handled) {
  const res = await fetch(`${BASE_URL}/conversations/${sessionId}/handled`, {
    method: 'POST',
    headers: { 
      'Content-Type': 'application/json',
      'x-dashboard-token': DASHBOARD_TOKEN 
    },
    body: JSON.stringify({ handled }),
  });
  if (!res.ok) throw new Error('Failed to update conversation status');
  return res.json();
}

export async function deleteAllConversations() {
  const res = await fetch(`${BASE_URL}/conversations`, {
    method: 'DELETE',
    headers: { 'x-dashboard-token': DASHBOARD_TOKEN }
  });
  if (!res.ok) throw new Error('Failed to delete all conversations');
  return res.json();
}

export async function approveDraft(sessionId, approvedMessage) {
  const res = await fetch(`${BASE_URL}/conversations/${sessionId}/approve`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-dashboard-token': DASHBOARD_TOKEN
    },
    body: JSON.stringify({ approved_message: approvedMessage })
  });
  if (!res.ok) {
    let detail = 'Failed to approve draft';
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      // Keep the generic message when the server did not return JSON.
    }
    throw new Error(detail);
  }
  return res.json();
}

/**
 * Maria sends a message straight to a customer — approving an AI draft, or
 * replying manually to any conversation (works even when not paused).
 */
export async function sendConversationMessage(sessionId, message) {
  const res = await fetch(`${BASE_URL}/conversations/${sessionId}/send`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-dashboard-token': DASHBOARD_TOKEN
    },
    body: JSON.stringify({ message })
  });
  if (!res.ok) throw new Error('Failed to send message');
  return res.json();
}

/**
 * Public poll for the chat widget. Returns the transcript plus whether the
 * conversation is paused waiting for Maria's draft approval.
 * @returns {Promise<{messages: Array<{role: string, content: string}>, is_paused: boolean, needs_human: boolean}>}
 */
export async function pollConversation(sessionId) {
  const res = await fetch(`${BASE_URL}/chat/${sessionId}/poll`);
  if (!res.ok) throw new Error('Failed to poll conversation');
  return res.json();
}