import { useEffect, useState } from 'react'
import { 
  getConversations, 
  setConversationHandled, 
  deleteAllConversations, 
  getConversationMessages, 
  approveDraft 
} from '../api.js'
import { UserCircle2, CheckCircle, AlertCircle, MessageSquare, Trash2, X, Bell, Send } from 'lucide-react'

export default function Dashboard() {
  const [conversations, setConversations] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [stats, setStats] = useState(null)
  
  const [activeTab, setActiveTab] = useState('all') // all, qualified, followups
  
  const [activeSessionId, setActiveSessionId] = useState(null)
  const [transcript, setTranscript] = useState([])
  const [loadingTranscript, setLoadingTranscript] = useState(false)

  // Draft Mode States
  const [draft, setDraft] = useState('')
  const [isPaused, setIsPaused] = useState(false)
  const [isApproving, setIsApproving] = useState(false)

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
    setActiveSessionId(sessionId)
    setLoadingTranscript(true)
    setTranscript([])
    setDraft('')
    setIsPaused(false)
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
    if (!activeSessionId || !draft) return
    setIsApproving(true)
    try {
      await approveDraft(activeSessionId, draft)
      // Optimistically update the UI
      setTranscript(prev => [...prev, { role: 'agent', content: draft }])
      setIsPaused(false)
      setDraft('')
    } catch (err) {
      alert("Failed to approve draft")
    } finally {
      setIsApproving(false)
    }
  }

  if (loading && conversations.length === 0) return <div className="dashboard-loading">Loading Dashboard...</div>
  if (error) return <div className="dashboard-error">Error: {error}</div>

  // Filters
  const allChats = conversations
  const qualifiedLeads = conversations.filter(c => c.needs_human && !c.handled)
  const followUps = [] // Example for future implementation of scheduler queue

  return (
    <div className="dashboard-container">
      <header className="dashboard-header">
        <h1>Maria's Dashboard <span className="title-sub">The Hangmaster AI</span></h1>
        
        <div className="dashboard-tabs">
            <button className={`tab-btn ${activeTab === 'all' ? 'active' : ''}`} onClick={() => setActiveTab('all')}>All Chats</button>
            <button className={`tab-btn ${activeTab === 'qualified' ? 'active' : ''}`} onClick={() => setActiveTab('qualified')}>
                Qualified Leads {qualifiedLeads.length > 0 && <span className="badge">{qualifiedLeads.length}</span>}
            </button>
            <button className={`tab-btn ${activeTab === 'followups' ? 'active' : ''}`} onClick={() => setActiveTab('followups')}>Follow-Ups Queue</button>
        </div>

        <button className="btn-delete-all" onClick={handleDeleteAll}>
          <Trash2 size={16} /> Delete All
        </button>
      </header>

      <div className="dashboard-content single-column">
        {activeTab === 'all' && (
          <div className="dashboard-column">
            <h2>Live Monitor (All Interactions)</h2>
            <div className="conversation-list">
              {allChats.length === 0 ? <p className="empty-state">No chats found.</p> : null}
              {allChats.map(conv => (
                <div key={conv.session_id} className="conversation-card">
                  <div className="card-header">
                    <UserCircle2 size={24} color="#666" />
                    <span className="session-id">{conv.session_id.substring(0, 8)}...</span>
                    <span className="time">{new Date(conv.created_at).toLocaleTimeString()}</span>
                  </div>
                  {conv.phone_number && <div className="lead-data phone">📞 {conv.phone_number}</div>}
                  {conv.tv_sizes && <div className="lead-data">📺 {conv.tv_sizes.join(', ')}"</div>}
                  <div className="card-actions">
                    <button onClick={() => handleViewTranscript(conv.session_id)} className="btn-view-chat">
                      <MessageSquare size={14} /> View Chat
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {activeTab === 'qualified' && (
          <div className="dashboard-column needs-attention">
            <h2>Qualified & Draft Approvals <AlertCircle size={20} color="#e53935" /></h2>
            <div className="conversation-list">
               {qualifiedLeads.length === 0 ? <p className="empty-state">No leads need attention right now. Great job!</p> : null}
               {qualifiedLeads.map(conv => (
                <div key={conv.session_id} className="conversation-card attention">
                  <div className="card-header">
                    <UserCircle2 size={24} color="#e53935" />
                    <span className="session-id">{conv.session_id.substring(0, 8)}...</span>
                    <span className="time">{new Date(conv.created_at).toLocaleTimeString()}</span>
                  </div>
                  <div className="handover-packet">
                    <strong>HANDOVER PACKET</strong><br/>
                    {conv.phone_number && <div>📞 {conv.phone_number}</div>}
                    {conv.tv_sizes && <div>📺 {conv.tv_sizes.join(', ')}"</div>}
                  </div>
                  <div className="card-actions">
                    <button onClick={() => handleViewTranscript(conv.session_id)} className="btn-view-chat">
                      <MessageSquare size={14} /> View Chat / Edit Draft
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

        {activeTab === 'followups' && (
          <div className="dashboard-column">
            <h2>Automated Follow-Up Queue <Bell size={20} color="#f57c00" /></h2>
            <div className="conversation-list">
               <p className="empty-state">Scheduler is running. No follow-ups currently queued.</p>
            </div>
          </div>
        )}
      </div>

      {/* Transcript Modal */}
      {activeSessionId && (
        <div className="modal-overlay" onClick={() => setActiveSessionId(null)}>
          <div className="modal-content" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <h3>Chat Transcript & Draft Approval</h3>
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
                      <strong>{msg.role === 'agent' ? 'AI Agent' : 'Customer'}: </strong>
                      {msg.content}
                    </div>
                  ))}
                </div>
              )}
            </div>
            
            {/* Draft Approval Area */}
            {isPaused && (
              <div className="draft-approval-area" style={{ padding: '16px', borderTop: '2px solid #eee', background: '#fff9e6' }}>
                <h3 style={{ display: 'flex', alignItems: 'center', gap: '8px', color: '#f59e0b', marginBottom: '12px' }}>
                  <AlertCircle size={20} /> AI Draft Waiting Approval
                </h3>
                <textarea 
                  style={{ width: '100%', minHeight: '100px', padding: '8px', marginBottom: '12px', borderRadius: '4px', border: '1px solid #ccc', boxSizing: 'border-box' }}
                  className="draft-edit-box"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  disabled={isApproving}
                />
                <button 
                  style={{ display: 'flex', alignItems: 'center', gap: '8px', background: '#0084ff', color: 'white', border: 'none', padding: '10px 16px', borderRadius: '4px', cursor: 'pointer', fontWeight: 'bold' }}
                  className="approve-btn" 
                  onClick={handleApprove}
                  disabled={isApproving || !draft}
                >
                  <Send size={16} /> {isApproving ? 'Sending...' : 'Approve & Send to Customer'}
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}