import React, { useState, useEffect, useRef } from 'react'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import './App.css'

const API_BASE_URL = 'http://localhost:8000/api'

function App() {
  const [isLoggedIn, setIsLoggedIn] = useState(false)
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState(null)
  const messagesEndRef = useRef(null)

  useEffect(() => {
    // Check for token in URL params (OAuth callback)
    const urlParams = new URLSearchParams(window.location.search)
    const urlToken = urlParams.get('token')
    
    if (urlToken) {
      localStorage.setItem('token', urlToken)
      window.history.replaceState({}, document.title, window.location.pathname)
    }

    checkAuthStatus()
  }, [])

  useEffect(() => {
    scrollToBottom()
  }, [messages, isLoading])

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  const showError = (msg) => {
    setError(msg)
    setTimeout(() => setError(null), 5000)
  }

  const getToken = () => localStorage.getItem('token')

  const checkAuthStatus = async () => {
    const token = getToken()
    if (!token) {
      setIsLoggedIn(false)
      return
    }

    try {
      const response = await fetch(`${API_BASE_URL}/auth_status`, {
        headers: { 'Authorization': `Bearer ${token}` }
      })
      if (response.ok) {
        const data = await response.json()
        setIsLoggedIn(data.logged_in)
        // If logged in, we could theoretically fetch chat history here if API supported it
      } else {
        localStorage.removeItem('token')
        setIsLoggedIn(false)
      }
    } catch (err) {
      console.error('Error checking auth', err)
      setIsLoggedIn(false)
    }
  }

  const handleLogin = () => {
    window.location.href = `${API_BASE_URL}/auth/login`
  }

  const handleLogout = () => {
    localStorage.removeItem('token')
    setIsLoggedIn(false)
    setMessages([])
  }

  const resetConversation = async () => {
    if (!window.confirm('Are you sure you want to clear your chat history?')) return
    const token = getToken()
    try {
      await fetch(`${API_BASE_URL}/reset_conversation`, {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${token}` }
      })
      setMessages([])
      setMessages([{ text: 'Conversation history has been cleared.', role: 'assistant' }])
    } catch (err) {
      showError('Failed to clear history')
    }
  }

  const sendMessage = async (textOveride = '') => {
    const textToSend = textOveride || input.trim()
    if (!textToSend || !isLoggedIn) return

    setInput('')
    setMessages(prev => [...prev, { text: textToSend, role: 'user' }])
    setIsLoading(true)

    try {
      const response = await fetch(`${API_BASE_URL}/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${getToken()}`
        },
        body: JSON.stringify({ message: textToSend })
      })

      if (!response.ok) {
        const errData = await response.json().catch(() => ({}))
        throw new Error(errData.detail || errData.error || `Server error ${response.status}`)
      }

      const data = await response.json()
      setMessages(prev => [...prev, { text: data.reply || data.response || "No response", role: 'assistant' }])
    } catch (err) {
      setMessages(prev => [...prev, { text: `❌ Error: ${err.message}`, role: 'assistant' }])
      showError(err.message)
    } finally {
      setIsLoading(false)
    }
  }

  const sendExample = (text) => {
    if (!isLoggedIn) {
      showError('Please sign in first to create forms')
      return
    }
    sendMessage(text)
  }

  return (
    <div className="app-container">
      <header className="header">
        <div className="brand">
          <div className="brand-icon">
            <i className="fas fa-magic"></i>
          </div>
          <div className="brand-text">
            <h1>FormCraft AI</h1>
            <p>Professional Form Builder (FastAPI + React)</p>
          </div>
        </div>
        
        <div className="auth-section">
          <div className={`status-badge ${isLoggedIn ? 'connected' : 'disconnected'}`}>
            <i className="fas fa-circle"></i>
            <span>{isLoggedIn ? 'Connected' : 'Disconnected'}</span>
          </div>
          {isLoggedIn ? (
            <button onClick={handleLogout} className="auth-button logout">
              <i className="fas fa-sign-out-alt"></i>
              <span>Sign Out</span>
            </button>
          ) : (
            <button onClick={handleLogin} className="auth-button">
              <i className="fas fa-sign-in-alt"></i>
              <span>Sign In</span>
            </button>
          )}
        </div>
      </header>
      
      {error && <div className="error-message show">{error}</div>}
      
      <main className="main-container">
        <aside className="sidebar">
          <div className="sidebar-section">
            <h3 className="sidebar-title">
              <i className="fas fa-rocket"></i>
              Quick Start
            </h3>
            <div className="feature-list">
              <div className="feature-item" onClick={() => sendExample('Create a customer satisfaction survey with rating questions and feedback sections')}>
                <div className="feature-icon"><i className="fas fa-star"></i></div>
                <div className="feature-text">Customer Survey</div>
              </div>
              <div className="feature-item" onClick={() => sendExample('Create an event registration form with attendee details and preferences')}>
                <div className="feature-icon"><i className="fas fa-calendar"></i></div>
                <div className="feature-text">Event Registration</div>
              </div>
              <div className="feature-item" onClick={() => sendExample('Create an employee feedback form with performance ratings')}>
                <div className="feature-icon"><i className="fas fa-users"></i></div>
                <div className="feature-text">Employee Feedback</div>
              </div>
              <div className="feature-item" onClick={() => sendExample('Create a quiz with multiple choice questions and automatic scoring')}>
                <div className="feature-icon"><i className="fas fa-brain"></i></div>
                <div className="feature-text">Interactive Quiz</div>
              </div>
            </div>
          </div>
          
          <div className="sidebar-section">
            <h3 className="sidebar-title">
              <i className="fas fa-cogs"></i>
              Features
            </h3>
            <ul className="feature-list" style={{ listStyle: 'none', padding: 0 }}>
              <li style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', padding: '0.5rem 0', color: 'var(--text-secondary)', fontSize: '0.875rem' }}>
                <i className="fas fa-check" style={{ color: 'var(--success-color)' }}></i>
                All question types supported
              </li>
              <li style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', padding: '0.5rem 0', color: 'var(--text-secondary)', fontSize: '0.875rem' }}>
                <i className="fas fa-check" style={{ color: 'var(--success-color)' }}></i>
                Interactive form previews
              </li>
              <li style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', padding: '0.5rem 0', color: 'var(--text-secondary)', fontSize: '0.875rem' }}>
                <i className="fas fa-check" style={{ color: 'var(--success-color)' }}></i>
                Edit existing forms
              </li>
            </ul>
          </div>

          {isLoggedIn && (
            <div className="sidebar-section">
              <div style={{ padding: '0.5rem 0' }}>
                <button onClick={resetConversation} style={{ background: 'none', border: '1px solid #e2e8f0', borderRadius: '6px', padding: '8px 16px', color: '#64748b', cursor: 'pointer', width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px', fontSize: '0.875rem', transition: 'all 0.2s' }}>
                  <i className="fas fa-trash-alt"></i> Clear Chat History
                </button>
              </div>
            </div>
          )}
        </aside>
        
        <div className="chat-container">
          <div className="chat-header">
            <h2 className="chat-title">AI Assistant</h2>
            <p className="chat-subtitle">Describe your form and I'll create it for you</p>
          </div>
          
          <div className="messages" id="messages">
            {messages.length === 0 && !isLoading && (
               <div className="welcome-message">
                  <h3 className="welcome-title">Welcome to FormCraft AI</h3>
                  <p className="welcome-subtitle">
                    {isLoggedIn ? 'Describe what kind of form you would like to create!' : 'Sign in with Google to start creating AI-generated forms.'}
                  </p>
               </div>
            )}
            
            {messages.map((msg, idx) => (
              <div key={idx} className={`message ${msg.role}-message`}>
                {msg.role === 'assistant' ? (
                  <div dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(marked.parse(msg.text)) }} />
                ) : (
                  msg.text
                )}
                
                {msg.text.includes('Form Preview') && msg.text.includes('**Title:**') && (
                   <div style={{ background: 'linear-gradient(135deg, #f0f9ff, #e0f2fe)', borderLeft: '4px solid var(--primary-color)', padding: '10px', marginTop: '10px', borderRadius: '4px' }}>
                     <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginBottom: '0.5rem' }}>
                         <i className="fas fa-lightbulb" style={{ color: 'var(--warning-color)' }}></i>
                         <strong>Quick Actions</strong>
                     </div>
                     <div style={{ fontSize: '0.875rem', color: 'var(--text-secondary)' }}>
                         • Type <strong>"yes"</strong> to create this form<br/>
                         • Type <strong>"no"</strong> to cancel and start over<br/>
                         • Describe changes: <em>"Make question 2 required"</em>
                     </div>
                   </div>
                )}
              </div>
            ))}
            
            {isLoading && (
               <div className="loading show" id="loading">
                 <i className="fas fa-brain"></i>
                 <span>AI is crafting your response...</span>
                 <div className="loading-dots">
                     <div className="loading-dot"></div>
                     <div className="loading-dot"></div>
                     <div className="loading-dot"></div>
                 </div>
               </div>
            )}
            <div ref={messagesEndRef} />
          </div>
          
          <div className="input-container">
            <div className="input-form">
              <div className="input-wrapper">
                <textarea 
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey) {
                        e.preventDefault()
                        sendMessage()
                      }
                    }}
                    className="message-input" 
                    placeholder={isLoggedIn ? "Describe your form..." : "Please sign in to start chatting"}
                    rows={1}
                    disabled={!isLoggedIn || isLoading}
                />
              </div>
              <button 
                className="send-button" 
                onClick={() => sendMessage()}
                disabled={!isLoggedIn || isLoading || !input.trim()}
              >
                  <i className="fas fa-paper-plane"></i>
              </button>
            </div>
            
            <div className="quick-actions">
                <button className="quick-action" onClick={() => sendExample('Create a professional customer satisfaction survey')} disabled={!isLoggedIn}>
                    <i className="fas fa-chart-bar"></i> Survey
                </button>
                <button className="quick-action" onClick={() => sendExample('Create an event registration form')} disabled={!isLoggedIn}>
                    <i className="fas fa-calendar-check"></i> Registration
                </button>
            </div>
          </div>
        </div>
      </main>
    </div>
  )
}

export default App
