import type { AnswerResponse, ReferenceSelection, WorkspaceDocument } from '../api/contracts'
import { safeWebUrl } from '../api/client'
import { Icon } from './Icon'
import { CopyAnswerButton } from './CopyAnswerButton'
import { MarkdownText } from './MarkdownText'

const labels: Record<string, string> = {
  sufficient: '证据支持', partial: '部分回答', missing: '材料不足', insufficient: '材料不足',
  conflict: '来源冲突', uncertain: '尚不确定', needs_clarification: '需要澄清',
}

function summarizeReference(reference: AnswerResponse['references'][number]): string {
  const tags = new Set<string>()
  for (const source of reference.sources) {
    if (source.source_kind === 'document') tags.add('文档证据')
    else if (source.source_kind === 'web') tags.add('网页来源')
    else tags.add('查询附图')
  }
  return Array.from(tags).join(' · ') || '引用来源'
}

/** Render the public answer as structured Markdown, never as trusted HTML or internal model JSON. */
export function AnswerCard({ response, documents, onPreview, selected }: {
  response: AnswerResponse; documents: WorkspaceDocument[]
  onPreview: (selection: ReferenceSelection) => void; selected: ReferenceSelection | null
}) {
  const names = new Map(documents.map(document => [document.doc_id, document.display_name]))
  function select(referenceIndex: number, sourceIndex = 0) {
    const reference = response.references[referenceIndex]
    const source = reference.sources[sourceIndex]
    const label = source.source_kind === 'document' ? names.get(source.doc_id) ?? '文档来源'
      : source.source_kind === 'web' ? source.title || '网页来源' : '本次查询附图'
    onPreview({ queryId: response.query_id, evidenceId: reference.evidence_id, sourceIndex, source, label })
  }
  const referenceIndices = new Map(response.references.map((reference, index) => [reference.evidence_id, index]))
  const strippedAnswer = response.missing.length > 0
    ? response.answer.replace(/(?:^|\n)尚未获得可靠支持：[^\n]+。?\s*$/u, '').trim()
    : response.answer
  const displayAnswer = strippedAnswer || (response.missing.length > 0 ? '根据当前可用材料，暂无法完整确认该问题，缺失依据如下。' : response.answer)

  return <div className="answer-card">
    <div className="answer-heading"><span className="answer-avatar"><Icon name="brand" size={20} /></span>
      <strong>视界</strong><span className={`answer-status status-${response.answer_status}`}>
        {labels[response.answer_status] ?? '回答结果'}
      </span>
    </div>
    <MarkdownText text={displayAnswer} referenceIndices={referenceIndices} onSelectCitation={index => select(index)} />
    {response.missing.length > 0 && <div className="answer-detail"><h3>尚缺少的依据</h3>
      <ul>{response.missing.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
    {response.conflicts.length > 0 && <div className="answer-detail conflict-detail"><h3>需要核对的冲突</h3>
      <ul>{response.conflicts.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
    {(response.execution_status === 'degraded' || response.technical_warnings.length > 0) &&
      <p className="answer-warning"><Icon name="alert" size={16} />部分服务或处理步骤受限，当前回答仅保留已核实的内容。</p>}
    {response.references.length > 0 && <div className="answer-references"><h3>回答来源 · {response.references.length}</h3>
      {response.references.map((reference, index) => <div className="reference-card" key={reference.evidence_id}>
        <span className="reference-number">{index + 1}</span><div className="reference-body">
          <span className="reference-id" title={`引用编号：${reference.evidence_id}`}>{summarizeReference(reference)}</span>
          {reference.sources.map((source, sourceIndex) => <div className={`reference-source ${selected?.queryId === response.query_id && selected.evidenceId === reference.evidence_id && selected.sourceIndex === sourceIndex ? 'is-active' : ''}`} key={sourceIndex}>
            <Icon name={source.source_kind === 'web' ? 'globe' : source.source_kind === 'user_image' ? 'image' : 'file'} size={17} />
            {source.source_kind === 'document' ? <button type="button" className="source-open" aria-label={`预览来源 ${index + 1} 第 ${sourceIndex + 1} 项`} onClick={() => select(index, sourceIndex)}>
              {names.get(source.doc_id) ?? '文档来源'}<small>第 {source.page_number} 页{source.region_id ? ' · 区域证据' : ''}</small></button>
              : source.source_kind === 'web' ? <span><a href={safeWebUrl(source.url)} target="_blank" rel="noopener noreferrer">{source.title || '网页来源'}</a>
                <small>{source.content_kind === 'snippet' ? '搜索摘要' : '网页正文'} · {new URL(source.url).hostname}</small>
                <button type="button" className="text-button source-details" aria-label={`预览来源 ${index + 1} 第 ${sourceIndex + 1} 项`} onClick={() => select(index, sourceIndex)}>查看出处</button></span>
                : <button type="button" className="source-open" aria-label={`预览来源 ${index + 1} 第 ${sourceIndex + 1} 项`} onClick={() => select(index, sourceIndex)}>本次查询附图<small>仅用于当前问题</small></button>}
          </div>)}
        </div>
      </div>)}
      <p className="reference-help">点击引用或来源，查看实际证据。</p>
    </div>}
    <CopyAnswerButton response={response} documents={documents} />
  </div>
}
