import { useEffect, useRef, useState } from 'react'
import { ChatPanel } from './components/ChatPanel'
import { ConnectionDialog } from './components/ConnectionDialog'
import { DocumentLibrary } from './components/DocumentLibrary'
import { EvidencePanel } from './components/EvidencePanel'
import { Icon } from './components/Icon'
import { useWorkspace } from './hooks/useWorkspace'
import { useReferencePreview } from './hooks/useReferencePreview'
import type { ReferenceSelection } from './api/contracts'

/** Session-keyed body owns preview blobs and transcripts; both disappear on workspace changes. */
function WorkspaceBody({ workspace, evidenceOpen, onOpen, onClose, onConnect }: {
  workspace: ReturnType<typeof useWorkspace>; evidenceOpen: boolean
  onOpen: () => void; onClose: () => void; onConnect: () => void
}) {
  const preview = useReferencePreview(workspace.preview)
  const [conversationId, setConversationId] = useState(0)
  const returnFocus = useRef<HTMLElement | null>(null)
  function newConversation() {
    if (workspace.operation !== null) return
    preview.clear()
    returnFocus.current = null
    onClose()
    setConversationId(value => value + 1)
  }
  function close() { onClose(); returnFocus.current?.focus({ preventScroll: true }) }
  function select(item: ReferenceSelection) {
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    preview.select(item)
    onOpen()
  }
  useEffect(() => {
    function onKey(event: KeyboardEvent) { if (event.key === 'Escape' && evidenceOpen && !document.querySelector('dialog[open]')) close() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  })
  return <main className="workspace-grid">
    <DocumentLibrary {...workspace} onToggle={workspace.toggleDocument} onRefresh={() => { void workspace.refresh() }} onConnect={onConnect} onUpload={workspace.upload} />
    <ChatPanel key={conversationId} {...workspace} connected={workspace.status === 'connected'} onAsk={workspace.ask} onConnect={onConnect}
      onPreview={select} selectedReference={preview.selection} onNewConversation={newConversation} focusQuestion={conversationId > 0} />
    <div className={`evidence-backdrop ${evidenceOpen ? 'is-open' : ''}`} aria-hidden="true" onClick={close} />
    <EvidencePanel preview={preview} open={evidenceOpen} onClose={close} />
  </main>
}

/** Compose upload, query and document scope around a single authenticated workspace. */
export function App() {
  const workspace = useWorkspace()
  const [connectionOpen, setConnectionOpen] = useState(false)
  const [evidenceOpen, setEvidenceOpen] = useState(false)
  // A workspace change resets the drawer as well as its session-keyed contents.
  useEffect(() => { setEvidenceOpen(false) }, [workspace.sessionId])
  useEffect(() => {
    const media = window.matchMedia('(max-width: 1150px)')
    const sync = () => { if (!media.matches) setEvidenceOpen(false) }
    media.addEventListener('change', sync)
    return () => media.removeEventListener('change', sync)
  }, [])
  const connected = workspace.status === 'connected'
  const connectionLabel = { disconnected: '未连接', loading: '连接中', connected: '已连接', error: '连接失败' }[workspace.status]

  return <div className="app-shell">
    <header className="app-header">
      <a className="brand" href="/" aria-label="视界 VisionScope 首页">
        <span className="brand-mark"><Icon name="brand" size={30} /></span>
        <span>视界 <span className="brand-english">VisionScope</span></span>
      </a>
      <div className="header-divider" /><span className="active-tab">文档问答</span>
      <div className="header-actions">
        <span className={`connection-status ${connected ? 'is-connected' : ''}`} role="status"><span />{connectionLabel}</span>
        <button className="button connection-button" type="button" disabled={workspace.operation !== null} onClick={() => setConnectionOpen(true)}>
          <Icon name="plug" size={17} /><span>{connected ? '工作区连接' : '连接工作区'}</span>
        </button>
        {connected && <button type="button" className="text-button disconnect-button" title="断开并清空本次记录；后端在途任务可能继续执行" onClick={workspace.disconnect}>断开</button>}
        <button type="button" className="icon-button evidence-toggle" aria-label="切换证据预览"
          aria-expanded={evidenceOpen} aria-controls="evidence-panel" onClick={() => setEvidenceOpen(value => !value)}><Icon name="panel" /></button>
      </div>
    </header>
    <WorkspaceBody key={workspace.sessionId} workspace={workspace} evidenceOpen={evidenceOpen}
      onOpen={() => setEvidenceOpen(true)} onClose={() => setEvidenceOpen(false)} onConnect={() => setConnectionOpen(true)} />
    <ConnectionDialog open={connectionOpen} busy={workspace.status === 'loading'} error={workspace.error}
      onConnect={workspace.connect} onClose={() => setConnectionOpen(false)} />
  </div>
}
