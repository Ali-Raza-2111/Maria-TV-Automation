import { useEffect, useState } from 'react'
import { Link, Route, Routes } from 'react-router-dom'
import ChatBot from './components/ChatBot.jsx'
import Dashboard from './components/Dashboard.jsx'
import { createSessionId } from './api.js'

export default function App() {
  const [sessionId] = useState(createSessionId)

  return (
    <Routes>
      <Route path="/" element={<ChatBot sessionId={sessionId} />} />
      <Route path="/dashboard" element={<Dashboard />} />
    </Routes>
  )
}
