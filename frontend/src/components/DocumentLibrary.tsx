import { useRef, useState } from 'react'
import type { UploadTarget, WorkspaceDocument } from '../api/client'
import type { ConnectionStatus } from '../hooks/useWorkspace'
import type { UploadOutcome, WorkspaceOperation } from '../hooks/useWorkspace'
import { validateFile } from '../api/client'
import { Icon } from './Icon'

/** Display only server-registered documents; publication controls selection eligibility. */
export function DocumentLibrary({ documents, selectedIds, status, error, operation, onToggle, onRefresh, onConnect, onUpload }: {
  documents: WorkspaceDocument[]; selectedIds: string[]; status: ConnectionStatus; error: string
  onToggle: (id: string) => void; onRefresh: () => void; onConnect: () => void
  operation: WorkspaceOperation; onUpload: (file: File, target?: UploadTarget) => Promise<UploadOutcome>
}) {
  const [search, setSearch] = useState('')
  const connected = status === 'connected'
  const inputRef = useRef<HTMLInputElement>(null)
  const updateInputRef = useRef<HTMLInputElement>(null)
  const pendingTargetRef = useRef<{ docId: string; activeBuildId: string; displayName: string } | null>(null)
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null)
  const locked = !connected || operation !== null
  const visible = documents.filter(item => item.display_name.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()))

  async function upload(file: File, target?: UploadTarget) {
    const invalid = validateFile(file, 'document')
    if (invalid) { setNotice({ text: invalid, error: true }); return }
    setNotice(null)
    try {
      const { result, refreshed } = await onUpload(file, target)
      if (result.status === 'failed') {
        const reasons: Record<string, string> = {
          PUBLICATION_CONFLICT: '发布版本冲突，请刷新文档库后再操作。',
          BUILD_BUSY: '该文档正在建库，请等待现有任务完成。',
          ACCESS_DENIED: '无法访问目标文档，请刷新文档库。',
        }
        setNotice({ text: reasons[result.error_code ?? ''] ?? '文档建库失败，尚未发布；请检查材料与后端服务。', error: true })
      } else {
        setSearch('')
        const quality = result.preparation_status && result.preparation_status !== 'succeeded'
          ? '部分内容解析受限，请结合原文核对。' : ''
        const actionText = target?.targetDocId
          ? (result.reused ? '已复用最新版本构建' : '已更新并发布新版本')
          : (result.reused ? '已复用发布构建' : '已发布')
        setNotice({ text: `${file.name} ${actionText}，共\u00A0${result.pages}\u00A0页。${quality}${refreshed ? '' : '列表刷新失败，请手动刷新或重新连接；无需重复上传。'}`, error: false })
      }
    } catch (cause) {
      setNotice({ text: cause instanceof Error ? cause.message : '上传结果未确认，请刷新文档库。', error: true })
    }
  }

  return <aside className="library" aria-labelledby="library-title">
    <div className="panel-heading">
      <div><span className="eyebrow">WORKSPACE</span><h2 id="library-title">文档库</h2></div>
      <button className="icon-button" type="button" title="刷新文档列表" aria-label="刷新文档列表"
        onClick={onRefresh} disabled={locked}>
        <Icon name="refresh" className={status === 'loading' ? 'spinning' : ''} size={18} />
      </button>
    </div>
    <input ref={inputRef} hidden type="file" accept=".pdf,.png,.jpg,.jpeg" aria-label="选择上传文档"
      disabled={locked} onChange={event => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (file) void upload(file)
      }} />
    <input ref={updateInputRef} hidden type="file" accept=".pdf,.png,.jpg,.jpeg" aria-label="选择新版本文档"
      disabled={locked} onChange={event => {
        const file = event.target.files?.[0]
        event.target.value = ''
        const target = pendingTargetRef.current
        pendingTargetRef.current = null
        if (file && target) {
          void upload(file, { targetDocId: target.docId, expectedActiveBuildId: target.activeBuildId })
        }
      }} />
    <button type="button" className="button upload-button" disabled={locked} onClick={() => inputRef.current?.click()}>
      <Icon name={operation === 'upload' ? 'refresh' : 'upload'} className={operation === 'upload' ? 'spinning' : ''} />
      {operation === 'upload' ? '正在建库…' : '上传文档'}
    </button>
    <p className="upload-help">PDF / PNG / JPEG · 单文件最大 100MB</p>
    {notice && <p className={`upload-notice ${notice.error ? 'is-error' : ''}`} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    {operation === 'upload' && <p className="upload-notice" role="status">正在上传并建立索引，请等待发布结果。此过程可能需要几分钟。</p>}
    <label className="search-field"><Icon name="search" size={18} />
      <input aria-label="搜索文档" placeholder="搜索文档名称" value={search}
        onChange={event => setSearch(event.target.value)} disabled={!connected} />
    </label>
    <div className="library-list" aria-busy={status === 'loading'}>
      {status === 'loading' ? <div className="library-empty" role="status">
        <Icon name="refresh" size={28} className="spinning" /><h3>正在读取文档</h3><p>请稍候，正在连接工作区。</p>
      </div> : status === 'error' ? <div className="library-empty library-error" role="alert">
        <Icon name="alert" size={28} /><h3>工作区连接失败</h3><p>{error}</p>
        <button type="button" className="text-button" onClick={onConnect}>重新连接</button>
      </div> : !connected ? <div className="library-empty">
        <span className="empty-icon"><Icon name="layers" size={26} /></span>
        <h3>你的文档，从这里开始</h3><p>连接工作区后，已登记的文档<br />会显示在这里。</p>
        <button type="button" className="text-button" onClick={onConnect}>连接工作区</button>
      </div> : documents.length === 0 ? <div className="library-empty" role="status">
        <Icon name="file" size={28} /><h3>文档库还是空的</h3><p>工作区已连接，暂无已登记文档。</p>
      </div> : visible.length === 0 ? <div className="library-empty" role="status">
        <Icon name="search" size={28} /><h3>没有匹配的文档</h3><p>试试其他名称，或清空搜索。</p>
        <button type="button" className="text-button" onClick={() => setSearch('')}>清空搜索</button>
      </div> : <ul>{visible.map(document => <li key={document.doc_id} className={`document-item ${selectedIds.includes(document.doc_id) ? 'is-selected' : ''}`}>
        <label className="document-row">
          <input type="checkbox" checked={selectedIds.includes(document.doc_id)}
            disabled={locked || document.active_build_id === null} onChange={() => onToggle(document.doc_id)}
            aria-label={`选择文档 ${document.display_name}`} />
          <Icon name={/\.(png|jpe?g)$/i.test(document.display_name) ? 'image' : 'file'} size={24} />
          <span className="document-info"><span className="document-name" title={document.display_name}>{document.display_name}</span>
            <span className={`document-status ${document.active_build_id ? 'is-ready' : ''}`}>
              {document.active_build_id ? <><Icon name="check" size={12} />已就绪</> : '尚未发布'}
            </span>
          </span>
        </label>
        {document.active_build_id !== null && (
          <button
            type="button"
            className="document-update"
            disabled={locked}
            title={`上传新版本替换 ${document.display_name}`}
            aria-label={`更新文档 ${document.display_name} 版本`}
            onClick={() => {
              pendingTargetRef.current = {
                docId: document.doc_id,
                activeBuildId: document.active_build_id!,
                displayName: document.display_name,
              }
              updateInputRef.current?.click()
            }}
          >
            更新
          </button>
        )}
      </li>)}</ul>}
    </div>
    <div className="library-summary" aria-live="polite">已选择 <strong>{selectedIds.length}</strong> 份文档
      <span>共 {connected ? documents.length : 0} 份</span>
    </div>
    <div className="library-footer"><Icon name="layers" size={18} /><span>单工作区文档库</span></div>
  </aside>
}
