import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { AnswerResponse, QueryRequest, ReferenceSelection, WorkspaceDocument } from '../api/contracts'
import { validateFile } from '../api/client'
import type { WorkspaceOperation } from '../hooks/useWorkspace'
import { AnswerCard } from './AnswerCard'
import { Icon } from './Icon'

interface Turn {
  id: number
  question: string
  imageName?: string
  documents: WorkspaceDocument[]
  webAllowed: boolean
  response?: AnswerResponse
  error?: string
}

/** A page-local transcript sends only the current question, explicit scope and optional image.
 * Every turn captures its document names and web setting; later scope changes do not relabel it.
 */
export function ChatPanel({ documents, selectedIds, connected, operation, onAsk, onConnect, onPreview, selectedReference, onNewConversation, focusQuestion = false }: {
  documents: WorkspaceDocument[]; selectedIds: string[]; connected: boolean; operation: WorkspaceOperation
  onAsk: (body: QueryRequest, image: File | null) => Promise<AnswerResponse>; onConnect: () => void
  onPreview: (selection: ReferenceSelection) => void; selectedReference: ReferenceSelection | null
  onNewConversation: () => void
  focusQuestion?: boolean
}) {
  const [question, setQuestion] = useState('')
  const [webAllowed, setWebAllowed] = useState(false)
  const [image, setImage] = useState<File | null>(null)
  const [imagePreview, setImagePreview] = useState('')
  const [inputError, setInputError] = useState('')
  const [turns, setTurns] = useState<Turn[]>([])
  const inputRef = useRef<HTMLInputElement>(null)
  const messagesRef = useRef<HTMLDivElement>(null)
  const submitting = useRef(false)
  const alive = useRef(true)
  const nextId = useRef(0)
  const locked = !connected || operation !== null
  const hasScope = selectedIds.length > 0 || image !== null || webAllowed
  const length = Array.from(question).length

  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    if (!image) { setImagePreview(''); return }
    const url = URL.createObjectURL(image)
    setImagePreview(url)
    return () => URL.revokeObjectURL(url)
  }, [image])
  useEffect(() => {
    messagesRef.current?.scrollTo({ top: messagesRef.current.scrollHeight, behavior: 'auto' })
  }, [turns, operation])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (locked || submitting.current) return
    if (!question.trim() || length > 4000) { setInputError('请输入 1—4000 字符的问题。'); return }
    if (!hasScope) { setInputError('请选择文档、添加附图，或明确启用联网搜索。'); return }
    if (selectedIds.length > 100) { setInputError('每次最多选择 100 份文档，请缩小范围。'); return }
    submitting.current = true
    setInputError('')
    const id = ++nextId.current
    const turn: Turn = { id, question: question.trim(), imageName: image?.name,
      documents: documents.filter(document => selectedIds.includes(document.doc_id)), webAllowed }
    setTurns(previous => [...previous, turn])
    try {
      const response = await onAsk({ question: turn.question, doc_ids: [...selectedIds],
        source_mode: webAllowed ? 'web_allowed' : 'local_only', public_queries: [] }, image)
      if (!alive.current) return
      setTurns(previous => previous.map(item => item.id === id ? { ...item, response } : item))
      setQuestion('')
      setImage(null)
    } catch (cause) {
      if (!alive.current) return
      setTurns(previous => previous.map(item => item.id === id ? { ...item,
        error: cause instanceof Error ? cause.message : '查询未完成，请稍后重试。' } : item))
    } finally {
      submitting.current = false
    }
  }

  return <section className={`chat-panel ${turns.length ? 'has-conversation' : ''}`} aria-labelledby="chat-title">
    <div className="chat-heading"><div><h1 id="chat-title">{turns.length ? '文档问答' : '新对话'}</h1>
      <p>{selectedIds.length ? `基于所选 ${selectedIds.length} 份文档回答` : webAllowed ? '已允许使用公开网页资料' : '选择文档，让每个回答都有依据'}</p>
    </div><div className="chat-heading-actions"><span className="subtle-chip">{webAllowed ? '允许联网' : '仅本地材料'}</span>
      <button type="button" className="button new-chat-button" disabled={locked} onClick={onNewConversation}>
        <Icon name="plus" size={16} />新建对话</button></div></div>
    {turns.length === 0 ? <div className="welcome">
      <div className="welcome-symbol"><Icon name="brand" size={38} /></div><p className="eyebrow">READ · ASK · VERIFY</p>
      <h2>在文档中提问，<br />让回答回到证据。</h2>
      <p className="welcome-description">将文字、表格与图像放在一起理解。<br />从一个问题出发，找到值得核对的来源。</p>
      <div className="capabilities">
        <div><Icon name="layers" /><h3>明确文档范围</h3><p>选择本次需要查阅的材料</p></div>
        <div><Icon name="file" /><h3>组织多种证据</h3><p>关联文字、表格与图像</p></div>
        <div><Icon name="focus" /><h3>回到原文核对</h3><p>从回答引用定位来源</p></div>
      </div>
      {!connected && <button type="button" className="button button-primary welcome-connect" onClick={onConnect}><Icon name="plug" size={18} />连接工作区</button>}
      {connected && <p className="welcome-note"><Icon name="check" size={16} />上传或选择文档，也可以添加附图后提问。</p>}
    </div> : <div className="messages" ref={messagesRef} role="log" aria-label="本次问答记录" aria-live="polite">
      {turns.map(turn => <article className="chat-turn" key={turn.id}>
        <div className="question-bubble"><p>{turn.question}</p>
          {turn.imageName && <span className="turn-image"><Icon name="image" size={15} />{turn.imageName}</span>}
          <small>{turn.documents.length ? `已选 ${turn.documents.length} 份文档` : '未选文档'} · {turn.webAllowed ? '允许联网' : '仅本地材料'}</small>
        </div>
        {turn.response ? <AnswerCard response={turn.response} documents={turn.documents} onPreview={onPreview} selected={selectedReference} />
          : turn.error ? <div className="query-error" role="alert"><strong><Icon name="alert" size={17} />请求未完成</strong><p>{turn.error}</p></div>
            : <div className="query-pending" role="status"><Icon name="refresh" className="spinning" size={18} />{operation === 'image' ? '正在登记附图…' : '正在检索证据并生成回答…'}</div>}
      </article>)}
    </div>}
    <div className="composer-area"><form className="composer" onSubmit={submit}>
      {image && <div className="attachment-preview">{imagePreview && <img src={imagePreview} alt="查询附图预览" />}
        <span><strong>{image.name}</strong><small>仅用于本次问题，不加入文档库</small></span>
        <button type="button" className="icon-button" aria-label="移除查询附图" disabled={locked} onClick={() => setImage(null)}><Icon name="close" size={17} /></button>
      </div>}
      <label className="sr-only" htmlFor="question">输入问题</label>
      <textarea id="question" rows={2} disabled={locked} value={question} autoFocus={focusQuestion}
        onChange={event => { setQuestion(event.target.value); setInputError('') }}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault()
            event.currentTarget.form?.requestSubmit()
          }
        }}
        placeholder={connected ? '输入问题，或添加图片…' : '连接工作区后开始提问…'} aria-describedby="question-help" />
      <div className="composer-controls">
        <input ref={inputRef} hidden type="file" accept=".png,.jpg,.jpeg" aria-label="选择查询附图" disabled={locked}
          onChange={event => {
            const file = event.target.files?.[0]; event.target.value = ''
            if (!file) return
            const invalid = validateFile(file, 'image')
            if (invalid) { setInputError(invalid); return }
            setImage(file); setInputError('')
          }} />
        <button type="button" className="icon-button" disabled={locked} aria-label="添加查询图片" title="添加 PNG/JPEG 图片，最大 10MB" onClick={() => inputRef.current?.click()}><Icon name="attach" /></button>
        <span className="scope-label"><Icon name="file" size={15} />{selectedIds.length ? `${selectedIds.length} 份文档` : '未选文档'}</span>
        <button type="button" role="switch" aria-checked={webAllowed} aria-label="联网搜索" disabled={locked}
          className={`web-control web-switch ${webAllowed ? 'is-on' : ''}`} onClick={() => { setWebAllowed(value => !value); setInputError('') }}>
          <Icon name="globe" size={16} />联网搜索<span className="switch-off" />
        </button>
        <button type="submit" className="send-button" disabled={locked || !question.trim() || length > 4000} aria-label="发送问题"><Icon name="send" size={21} /></button>
      </div>
      <div className="composer-help" id="question-help"><span>{webAllowed ? '允许外发当前问题进行公开搜索，请勿输入敏感内容 · Enter 发送' : '选择文档或添加附图，联网默认关闭 · Enter 发送 / Shift+Enter 换行'}</span>
        <span className={length > 4000 ? 'over-limit' : ''}>{length} / 4000</span></div>
      {inputError && <p className="input-error" role="alert">{inputError}</p>}
    </form><p className="composer-note">每次仅提交当前问题与所选材料 · 重要信息请结合原文核对</p></div>
  </section>
}
