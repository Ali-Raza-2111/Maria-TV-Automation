import { useCallback, useRef, useState, useEffect } from 'react'
import { ApiError, sendMessage, pollConversation } from '../api.js'
import { Send, UserCircle2 } from 'lucide-react'

const GREETING = {
  role: 'assistant',
  content: "Hey! Thanks for reaching out about TV mounting. What size TV are you looking to get up on the wall?",
}

const HANDOFF_NOTICE = 'Maria has been notified and will take over shortly.'

const POLL_INTERVAL_MS = 3000

export default function ChatBot({ sessionId }) {
  const [messages, setMessages] = useState([GREETING])
  const [input, setInput] = useState('')
  const [isSending, setIsSending] = useState(false)
  const [handedOff, setHandedOff] = useState(false)
  const [error, setError] = useState(null)
  // In draft mode the turn pauses for Maria's approval; the widget polls until
  // the approved message lands in the transcript. No placeholder text is ever
  // shown — the customer sees only a typing cue until Maria approves.
  const [awaitingApproval, setAwaitingApproval] = useState(false)

  const inFlight = useRef(false)
  const endRef = useRef(null)

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages.length, isSending, awaitingApproval])

  // Poll for the approved draft reply once the turn is paused for approval.
  useEffect(() => {
    if (!awaitingApproval) return

    let cancelled = false
    const timer = setInterval(async () => {
      try {
        const data = await pollConversation(sessionId)
        if (cancelled) return

        if (data.needs_human && !data.is_paused) {
          setHandedOff(true)
        }

        if (!data.is_paused) {
          setMessages((prev) => {
            // Append any agent messages we haven't rendered yet (dedupe by
            // content) — this is the approved reply Maria sent.
            const known = new Set(
              prev.filter((m) => m.role === 'assistant').map((m) => m.content)
            )
            const fresh = (data.messages || [])
              .filter((m) => m.role === 'agent' && !known.has(m.content))
              .map((m) => ({ role: 'assistant', content: m.content }))
            return fresh.length ? [...prev, ...fresh] : prev
          })
          setAwaitingApproval(false)
          clearInterval(timer)
        }
      } catch {
        // Transient poll failure — try again on the next tick.
      }
    }, POLL_INTERVAL_MS)

    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [awaitingApproval, sessionId])

  const handleSend = useCallback(async (event) => {
    event?.preventDefault()

    const text = input.trim()
    if (!text || inFlight.current || handedOff) return

    inFlight.current = true
    setIsSending(true)
    setError(null)
    setInput('')
    setMessages((prev) => [...prev, { role: 'user', content: text }])

    try {
      const data = await sendMessage({ sessionId, message: text })

      // An empty reply means the agent deliberately stayed quiet this turn
      // (draft mode pausing for Maria's approval, or an outage) — don't render
      // a bubble. In draft mode nothing is shown until Maria approves.
      const replyBubble = data.reply
        ? [{ role: 'assistant', content: data.reply }]
        : []

      setMessages((prev) => [
        ...prev,
        ...replyBubble,
        ...(data.needs_human_handoff
          ? [{ role: 'system', content: HANDOFF_NOTICE }]
          : []),
      ])

      if (data.needs_human_handoff) setHandedOff(true)

      // Draft mode: the turn pauses for Maria's approval. Poll until the
      // approved message lands in the transcript — never show a placeholder.
      if (data.is_paused && !data.blocked) {
        setAwaitingApproval(true)
      }
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : 'Something went wrong. Please try again.'
      setError(message)
      setInput(text)
      setMessages((prev) => prev.slice(0, -1))
    } finally {
      inFlight.current = false
      setIsSending(false)
    }
  }, [handedOff, input, sessionId])

  return (
    <div className="messenger-container">
      <div className="messenger-header">
        <div className="messenger-header-left">
          <div className="messenger-avatar">
            <UserCircle2 size={40} color="#0084ff" />
          </div>
          <div className="messenger-title">
            <h2>Maria's TV Mounting</h2>
            <span>Typically replies instantly</span>
          </div>
        </div>
      </div>

      <div className="messenger-messages" role="log">
        {messages.map((message, index) => (
          <div key={index} className={`msg-wrapper ${message.role}`}>
            {message.role === 'assistant' && (
               <div className="msg-avatar">
                 <UserCircle2 size={28} color="#ccc" />
               </div>
            )}
            <div className={`msg-bubble msg-${message.role}`}>
              {message.content}
            </div>
          </div>
        ))}

        {(isSending || awaitingApproval) && !handedOff && (
          <div className="msg-wrapper assistant typing">
             <div className="msg-avatar">
               <UserCircle2 size={28} color="#ccc" />
             </div>
             <div className="msg-bubble msg-assistant msg-typing">
               <span /><span /><span />
             </div>
          </div>
        )}
        <div ref={endRef} />
      </div>

      {error && (
        <div className="messenger-error">
          {error}
        </div>
      )}

      {handedOff && (
        <div className="messenger-handoff">
          ✅ {HANDOFF_NOTICE}
        </div>
      )}

      <form className="messenger-input-area" onSubmit={handleSend}>
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={handedOff ? 'Maria will pick up this conversation shortly' : 'Message...'}
          disabled={handedOff || isSending}
          autoFocus
        />
        <button type="submit" disabled={handedOff || isSending || !input.trim()}>
          <Send size={20} color={input.trim() ? '#0084ff' : '#ccc'} />
        </button>
      </form>
    </div>
  )
}