import { useEffect, useState } from 'react'
import type { AnswerResponse, WorkspaceDocument } from '../api/contracts'
import { Icon } from './Icon'

/** Copy the public answer and its actual source labels, preserving evidence IDs for matching. */
export function CopyAnswerButton({ response, documents }: { response: AnswerResponse; documents: WorkspaceDocument[] }) {
  const [status, setStatus] = useState<'idle' | 'pending' | 'copied' | 'error'>('idle')
  useEffect(() => {
    if (status !== 'copied') return
    const timer = window.setTimeout(() => setStatus('idle'), 2500)
    return () => window.clearTimeout(timer)
  }, [status])

  async function copy() {
    if (status === 'pending') return
    setStatus('pending')
    const names = new Map(documents.map(document => [document.doc_id, document.display_name]))
    const sources = response.references.map(reference => {
      const items = reference.sources.map(source => source.source_kind === 'document'
        ? `${names.get(source.doc_id) ?? '文档来源'}，第 ${source.page_number} 页`
        : source.source_kind === 'web' ? `${source.title || '网页来源'}：${source.url}` : '本次查询附图')
      return `[${reference.evidence_id}] ${items.join('；')}`
    })
    const sections = [response.answer]
    if (sources.length) sections.push(`来源：\n${sources.join('\n')}`)
    if (response.execution_status === 'degraded' || response.technical_warnings.length) {
      sections.push('部分服务或处理步骤受限，当前回答仅保留已核实的内容。')
    }
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable')
      await navigator.clipboard.writeText(sections.join('\n\n'))
      setStatus('copied')
    } catch { setStatus('error') }
  }

  return <div className="answer-actions">
    <button type="button" className="copy-answer-button" aria-label="复制回答" disabled={status === 'pending'} onClick={() => { void copy() }}>
      <Icon name={status === 'copied' ? 'check' : 'copy'} size={16} />{status === 'copied' ? '已复制' : '复制回答与来源'}
    </button>
    <span className={`copy-feedback ${status === 'error' ? 'is-error' : ''}`} role="status">
      {status === 'error' ? '复制未完成，请选中回答手动复制。' : status === 'copied' ? '回答与来源已复制。' : ''}
    </span>
  </div>
}
