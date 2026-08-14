import { useEffect, useRef } from 'react'

/**
 * Presentational transcript. All conversation state lives in App; this
 * component only renders and manages its own scroll position.
 */
export default function ChatWindow({ messages, isSending }) {
  const endRef = useRef(null)

  // Keep the newest message in view as the transcript grows.
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages.length, isSending])

  return (
    <div className="chat" role="log" aria-live="polite" aria-label="Conversation">
      {messages.map((message, index) => (
        <div
          // Messages are append-only, so index is a stable key here.
          key={index}
          className={`bubble bubble--${message.role}`}
        >
          {message.content}
        </div>
      ))}

      {isSending && (
        <div className="bubble bubble--assistant bubble--typing" aria-label="Typing">
          <span />
          <span />
          <span />
        </div>
      )}

      <div ref={endRef} />
    </div>
  )
}
