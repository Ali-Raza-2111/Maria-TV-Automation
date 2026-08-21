import { useEffect, useState } from 'react'
import { 
  getConversations, 
  setConversationHandled, 
  deleteAllConversations, 
  getConversationMessages, 
  approveDraft,
  sendConversationMessage
} from '../api.js'
import { UserCircle2, CheckCircle, AlertCircle, MessageSquare, Trash2, X, Bell, Send, MessageCircle, Phone, MapPin, Monitor, ShieldAlert } from 'lucide-react'

function displayName(conv) {
  return conv.full_name || 'Meta Customer'
}

function initials(name) {
  return name
    .split(' ')
    .filter(Boolean)
    .slice(0, 2)
    .map(w => w[0].toUpperCase())
    .join('') || '?'
}

function timeAgo(iso) {
  if (!iso) return ''
  const diff = Date.now() - new Date(iso).getTime()
  const mins = Math.floor(diff / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  if (days < 7) return `${days}d ago`
  return new Date(iso).toLocaleDateString()
}

export default function Dashboard() {
  const [conversations, setConversations] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [stats, setStats] = useState(null)
  
  const [activeTab, setActiveTab] = useState('all') // all, qualified
  
  const [activeSessionId, setActiveSessionId] = useState(null)
  const [activeConv, setActiveConv] = useState(null)
  const [transcript, setTranscript] = useState([])
  const [loadingTranscript, setLoadingTranscript] = useState(false)

  // Draft Mode States
  const [draft, setDraft] = useState('')
  const [isPaused, setIsPaused] = useState(false)
  const [isApproving, setIsApproving] = useState(false)
  const [isRejecting, setIsRejecting] = useState(false)

  // Manual reply box (always available)
  const [replyText, setReplyText] = useState('')
  const [isSendingReply, setIsSendingReply] = useState(false)

  const fetchDashboardData = async () => {
    try {
      const data = await getConversations()
      setConversations(data.conversations || [])
      setStats(data.stats)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchDashboardData()
    const interval = setInterval(fetchDashboardData, 5000)
    return () => clearInterval(interval)
  }, [])

  const handleToggleStatus = async (sessionId, currentStatus) => {
    try {
      await setConversationHandled(sessionId, !currentStatus)
      await fetchDashboardData()
      if (activeSessionId === sessionId) setActiveConv(prev => prev ? { ...prev, handled: !currentStatus } : prev)
    } catch (err) {
      alert("Failed to update status")
    }
  }

  const handleDeleteAll = async () => {
    if (!window.confirm("Are you sure you want to delete ALL conversations? This cannot be undone.")) return;
    try {
      setLoading(true)
      await deleteAllConversations()
      await fetchDashboardData()
    } catch (err) {
      alert("Failed to delete conversations")
      setLoading(false)
    }
  }

  const handleViewTranscript = async (sessionId) => {
    const conv = conversations.find(c => c.session_id === sessionId)
    setActiveSessionId(sessionId)
    setActiveConv(conv || null)
    setLoadingTranscript(true)
    setTranscript([])
    setDraft('')
    setIsPaused(false)
    setReplyText('')
    try {
      const data = await getConversationMessages(sessionId)
      setTranscript(data.messages || [])
      setIsPaused(data.is_paused || false)
      if (data.draft_reply) {
        setDraft(data.draft_reply)
      }
    } catch (err) {
      alert("Failed to load transcript")
    } finally {
      setLoadingTranscript(false)
    }
  }

  const handleApprove = async () => {
    if (!activeSessionId || !draft.trim()) return
    setIsApproving(true)
    try {
      await approveDraft(activeSessionId, draft.trim())
      setTranscript(prev => [...prev, { role: 'agent', content: draft.trim() }])
      setIsPaused(false)
      setDraft('')
    } catch (err) {
      alert("Failed to approve draft")
    } finally {
      setIsApproving(false)
    }
  }

  const handleReject = async () => {
    if (!activeSessionId) return
    setIsRejecting(true)
    try {
      await approveDraft(activeSessionId, '')
      setIsPaused(false)
      setDraft('')
    } catch (err) {
      alert("Failed to reject draft")
    } finally {
      setIsRejecting(false)
    }
  }

  const handleSendReply = async () => {
    const text = replyText.trim()
    if (!activeSessionId || !text) return
    setIsSendingReply(true)
    try {
      await sendConversationMessage(activeSessionId, text)
      setTranscript(prev => [...prev, { role: 'agent', content: text }])
      setReplyText('')
      setIsPaused(false)
      setDraft('')
      fetchDashboardData()
    } catch (err) {
      alert("Failed to send message")
    } finally {
      setIsSendingReply(false)
    }
  }

  if (loading && conversations.length === 0) return <div className="dashboard-loading">Loading Dashboard...</div>
  if (error) return <div className="dashboard-error">Error: {error}</div>

  // Filters
  const allChats = conversations
  const qualifiedLeads = conversations.filter(c => c.needs_human && !c.handled)

  return (
    <div className="dashboard-container">
      <header className="dashboard-header">
        <h1>Maria's Dashboard <span className="title-sub">The Hangmaster AI</span></h1>
        
        <div className="dashboard-tabs">
            <button className={`tab-btn ${activeTab === 'all' ? 'active' : ''}`} onClick={() => setActiveTab('all')}>All Chats</button>
            <button className={`tab-btn ${activeTab === 'qualified' ? 'active' : ''}`} onClick={() => setActiveTab('qualified')}>
                Needs Attention {qualifiedLeads.length > 0 && <span className="badge">{qualifiedLeads.length}</span>}
            </button>
        </div>

        <button className="btn-delete-all" onClick={handleDeleteAll}>
          <Trash2 size={16} /> Delete All
        </button>
      </header>

      {stats && (
        <div className="dashboard-stats">
          <div className="stat">Total {stats.total}</div>
          <div className="stat">Active {stats.active}</div>
          <div className="stat alert">Needs Attention {stats.needs_attention}</div>
          <div className="stat">Handled {stats.handled}</div>
          <div className="stat">Phone Collected {stats.with_phone_number}</div>
        </div>
      )}

      <div className="dashboard-content single-column">
        {activeTab === 'all' && (
          <div className="dashboard-column">
            <h2>Live Monitor (All Interactions)</h2>
            <div className="conversation-list">
              {allChats.length === 0 ? <p className="empty-state">No chats found.</p> : null}
              {allChats.map(conv => (
                <div key={conv.session_id} className={`conversation-card ${conv.needs_human && !conv.handled ? 'attention' : ''}`}>
                  <div className="card-header">
                    <div className="avatar">
                      {initials(displayName(conv))}
                    </div>
                    <div className="card-name-wrap">
                      <span className="customer-name">
                        {displayName(conv)}
                        {conv.needs_human && !conv.handled && (
                          <span className="needs-human-dot" title="Needs attention" />
                        )}
                      </span>
                      <span className="card-meta">
                        <span className={`source-badge ${conv.source || 'web'}`}>
                          {(conv.source || 'web') === 'meta' ? 'Meta' : 'Web'}
                        </span>
                        {conv.suburb && <span>· {conv.suburb}</span>}
                      </span>
                    </div>
                    <span className="time">{timeAgo(conv.created_at)}</span>
                  </div>
                  {conv.last_customer_message && (
                    <div className="last-message">“{conv.last_customer_message}”</div>
                  )}
                  <div className="lead-chips">
                    {conv.phone_number && <span className="chip chip-phone"><Phone size={12} /> {conv.phone_number}</span>}
                    {conv.tv_sizes && conv.tv_sizes.length > 0 && <span className="chip"><Monitor size={12} /> {conv.tv_sizes.join(', ')}"</span>}
                    {conv.full_name && <span className="chip"><UserCircle2 size={12} /> {conv.full_name}</span>}
                  </div>
                  <div className="card-actions">
                    <button onClick={() => handleViewTranscript(conv.session_id)} className="btn-view-chat">
                      <MessageSquare size={14} /> View Chat
                    </button>
                    {conv.needs_human && !conv.handled && (
                      <button onClick={() => handleToggleStatus(conv.session_id, conv.handled)} className="btn-mark-done">
                        <CheckCircle size={16} /> Handled
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {activeTab === 'qualified' && (
          <div className="dashboard-column needs-attention">
            <h2>Needs Attention <AlertCircle size={20} color="#e53935" /></h2>
            <div className="conversation-list">
               {qualifiedLeads.length === 0 ? <p className="empty-state">No leads need attention right now. Great job!</p> : null}
               {qualifiedLeads.map(conv => (
                <div key={conv.session_id} className="conversation-card attention">
                  <div className="card-header">
                    <div className="avatar avatar-alert">
                      {initials(displayName(conv))}
                    </div>
                    <div className="card-name-wrap">
                      <span className="customer-name">{displayName(conv)}</span>
                      <span className="card-meta">
                        <span className={`source-badge ${conv.source || 'web'}`}>
                          {(conv.source || 'web') === 'meta' ? 'Meta' : 'Web'}
                        </span>
                        {conv.suburb && <span>· {conv.suburb}</span>}
                      </span>
                    </div>
                    <span className="time">{timeAgo(conv.created_at)}</span>
                  </div>
                  <div className="handover-packet">
                    <strong>HANDOVER PACKET</strong><br/>
                    {conv.full_name && <div>👤 {conv.full_name}</div>}
                    {conv.phone_number && <div>📞 {conv.phone_number}</div>}
                    {conv.tv_sizes && conv.tv_sizes.length > 0 && <div>📺 {conv.tv_sizes.join(', ')}"</div>}
                    {conv.suburb && <div>📍 {conv.suburb}</div>}
                  </div>
                  {conv.last_customer_message && (
                    <div className="last-message">“{conv.last_customer_message}”</div>
                  )}
                  <div className="card-actions">
                    <button onClick={() => handleViewTranscript(conv.session_id)} className="btn-view-chat">
                      <MessageSquare size={14} /> View Chat / Reply
                    </button>
                    <button onClick={() => handleToggleStatus(conv.session_id, conv.handled)} className="btn-mark-done">
                      <CheckCircle size={16} /> Confirm Booking & Handled
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Transcript Modal */}
      {activeSessionId && (
        <div className="modal-overlay" onClick={() => setActiveSessionId(null)}>
          <div className="modal-content" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title-wrap">
                <div className="avatar">
                  {initials(displayName(activeConv || {}))}
                </div>
                <div>
                  <h3>{displayName(activeConv || {})}</h3>
                  <span className="card-meta">
                    <span className={`source-badge ${(activeConv?.source) || 'web'}`}>
                      {(activeConv?.source || 'web') === 'meta' ? 'Meta Messenger' : 'Web Chat'}
                    </span>
                    {activeConv?.suburb && <span> · {activeConv.suburb}</span>}
                  </span>
                </div>
              </div>
              <button className="btn-close" onClick={() => setActiveSessionId(null)}><X size={20} /></button>
            </div>
            <div className="modal-body">
              {loadingTranscript ? (
                <p>Loading messages...</p>
              ) : transcript.length === 0 ? (
                <p>No messages found.</p>
              ) : (
                <div className="transcript-messages">
                  {transcript.map((msg, idx) => (
                    <div key={idx} className={`transcript-msg ${msg.role}`}>
                      {msg.content}
                    </div>
                  ))}
                </div>
              )}
            </div>
            
            {/* Draft Approval Area */}
            {isPaused && (
              <div className="draft-approval-area">
                <h3 className="draft-title">
                  <AlertCircle size={18} /> AI Draft Waiting Your Approval
                </h3>
                <textarea 
                  className="draft-edit-box"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  disabled={isApproving || isRejecting}
                  placeholder="Edit the AI's draft, or write a completely new message..."
                />
                <div className="draft-actions">
                  <button 
                    className="approve-btn" 
                    onClick={handleApprove}
                    disabled={isApproving || isRejecting || !draft.trim()}
                  >
                    <Send size={16} /> {isApproving ? 'Sending...' : 'Approve & Send'}
                  </button>
                  <button 
                    className="reject-btn" 
                    onClick={handleReject}
                    disabled={isApproving || isRejecting}
                  >
                    <X size={16} /> {isRejecting ? 'Rejecting...' : 'Reject'}
                  </button>
                </div>
              </div>
            )}

            {/* Manual reply box — always available */}
            {!isPaused && (
              <div className="manual-reply-area">
                <h4 className="reply-title">
                  <MessageCircle size={16} /> Reply to customer
                </h4>
                <div className="reply-row">
                  <textarea
                    className="reply-box"
                    value={replyText}
                    onChange={(e) => setReplyText(e.target.value)}
                    disabled={isSendingReply}
                    placeholder="Type a message and send it straight to the customer..."
                    rows={2}
                  />
                  <button
                    className="approve-btn"
                    onClick={handleSendReply}
                    disabled={isSendingReply || !replyText.trim()}
                    title="Send now"
                  >
                    <Send size={16} /> {isSendingReply ? 'Sending...' : 'Send'}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}