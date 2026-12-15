import { useEffect, useRef, useState } from 'react'
import type { useReferencePreview } from '../hooks/useReferencePreview'
import { Icon } from './Icon'

type Preview = ReturnType<typeof useReferencePreview>
type Box = [number, number, number, number]

/** The image is the canvas: percentage overlays use its rendered dimensions at every zoom. */
function PreviewImage({ url, zoom, box, locate, onError }: {
  url: string; zoom: number; box?: Box; locate: number; onError: () => void
}) {
  const stageRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLDivElement>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    const stage = stageRef.current, canvas = canvasRef.current
    if (!loaded || !stage || !canvas || !box) return
    stage.scrollTo({
      left: canvas.offsetLeft + (box[0] + box[2]) / 2 * canvas.clientWidth - stage.clientWidth / 2,
      top: canvas.offsetTop + (box[1] + box[3]) / 2 * canvas.clientHeight - stage.clientHeight / 2,
      behavior: 'auto',
    })
  }, [loaded, zoom, box, locate])

  return <div className="preview-stage" ref={stageRef} tabIndex={0} aria-label="来源图片，可滚动查看">
    <div className="preview-canvas" ref={canvasRef} style={{ width: `${zoom}%` }}>
      <img src={url} alt="实际引用的来源图片" draggable={false} onLoad={() => setLoaded(true)} onError={onError} />
      {loaded && box && <span className="citation-highlight" aria-label="引用位置高亮" style={{
        left: `${box[0] * 100}%`, top: `${box[1] * 100}%`,
        width: `${(box[2] - box[0]) * 100}%`, height: `${(box[3] - box[1]) * 100}%`,
      }} />}
    </div>
  </div>
}

function formatFetchedAt(raw: string): string {
  const timestamp = Date.parse(raw)
  if (Number.isNaN(timestamp)) return raw
  try {
    return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(timestamp))
  } catch {
    return raw
  }
}

/** Source preview shares the answer's identity; it never offers arbitrary page or file access. */
export function EvidencePanel({ preview, open, onClose }: { preview: Preview; open: boolean; onClose: () => void }) {
  const { selection, resource, view, status } = preview
  const [zoom, setZoom] = useState(100)
  const [highlight, setHighlight] = useState(true)
  const [locate, setLocate] = useState(0)
  const panelRef = useRef<HTMLElement>(null)
  const source = selection?.source
  const box = source?.source_kind === 'document' ? source.bbox_norm : undefined
  const canHighlight = view === 'page' && box && box[2] > box[0] && box[3] > box[1]

  useEffect(() => { setZoom(100); setHighlight(true) }, [selection, view])
  useEffect(() => { if (open && selection) panelRef.current?.focus({ preventScroll: true }) }, [open, selection])

  return <aside ref={panelRef} tabIndex={-1} id="evidence-panel" className={`evidence-panel ${open ? 'is-open' : ''}`} aria-labelledby="evidence-title">
    <div className="panel-heading"><div><span className="eyebrow">SOURCE VIEW</span><h2 id="evidence-title">证据预览</h2></div>
      <button className="icon-button evidence-toggle" type="button" aria-label="关闭证据预览" onClick={onClose}><Icon name="close" /></button>
      <span className="subtle-chip evidence-chip">{selection ? source?.source_kind === 'web' ? '网页来源' : '实际引用' : '等待引用'}</span>
    </div>
    {!selection ? <div className="evidence-content"><div className="paper-placeholder" aria-hidden="true"><span /><span /><span /><div /><span /><span /></div>
      <span className="evidence-focus"><Icon name="focus" size={28} /></span><h3>让证据看得见</h3>
      <p>点击回答中的引用，<br />查看对应原页、截图或网页出处。</p>
      <div className="source-note"><Icon name="focus" size={17} /><span>文档引用可定位并高亮原文位置</span></div>
    </div> : <div className="selected-preview">
      <div className="preview-source-heading"><Icon name={source?.source_kind === 'web' ? 'globe' : source?.source_kind === 'user_image' ? 'image' : 'file'} size={20} />
        <div><strong title={selection.label}>{selection.label}</strong>
          <span>{source?.source_kind === 'document' ? `第 ${source.page_number} 页` : source?.source_kind === 'web'
            ? source.content_kind === 'snippet' ? '搜索摘要来源' : '网页正文来源' : '会话临时附图 · 仅用于当前问题'}</span>
        </div>
      </div>
      {source?.source_kind === 'document' && source.region_id && <div className="preview-tabs" role="group" aria-label="来源视图">
        <button type="button" aria-pressed={view === 'page'} onClick={() => preview.setView('page')}>整页</button>
        <button type="button" aria-pressed={view === 'source'} onClick={() => preview.setView('source')}>区域截图</button>
      </div>}
      {status === 'loading' ? <div className="preview-state" role="status"><Icon name="refresh" className="spinning" size={25} /><h3>正在读取来源</h3><p>正在核对访问范围并加载资源。</p></div>
        : status === 'error' ? <div className="preview-state preview-error" role="alert"><Icon name="alert" size={25} /><h3>来源暂时无法显示</h3><p>{preview.error}</p>
          <button type="button" className="button" onClick={preview.retry}>重新加载</button></div>
          : resource?.kind === 'image' ? <>
            <div className="preview-toolbar" role="group" aria-label="图片查看工具">
              <button type="button" className="icon-button" aria-label="缩小来源图片" disabled={zoom <= 50} onClick={() => setZoom(value => Math.max(50, value - 25))}><Icon name="minus" size={16} /></button>
              <button type="button" className="zoom-reset" title="适合宽度" aria-label="适合宽度" onClick={() => setZoom(100)}>{zoom}%</button>
              <button type="button" className="icon-button" aria-label="放大来源图片" disabled={zoom >= 300} onClick={() => setZoom(value => Math.min(300, value + 25))}><Icon name="plus" size={16} /></button>
              {canHighlight && <><span className="toolbar-divider" /><button type="button" className="icon-button" title="定位引用" aria-label="定位引用" onClick={() => { setHighlight(true); setLocate(value => value + 1) }}><Icon name="focus" size={17} /></button>
                <button type="button" className="highlight-toggle" role="switch" aria-checked={highlight} aria-label="显示引用高亮" onClick={() => setHighlight(value => !value)}>高亮</button></>}
            </div>
            <PreviewImage key={resource.url} url={resource.url} zoom={zoom} box={canHighlight && highlight ? box : undefined} locate={locate} onError={preview.imageFailed} />
            <p className="preview-caption">{canHighlight ? '绿色框标示回答引用的位置，可缩放或拖动滚动条核对。'
              : source?.source_kind === 'document' && view === 'source' ? '当前显示区域截图，切回整页可查看引用位置。' : '显示该回答实际引用的图片。'}</p>
          </> : resource?.kind === 'web' && source?.source_kind === 'web' ? <div className="web-preview">
            <span className="icon-tile"><Icon name="globe" size={26} /></span><h3>{source.title || '网页来源'}</h3>
            <p className="web-source-host">{new URL(resource.url).hostname}</p>
            <p>{source.content_kind === 'snippet' ? '本次回答取证使用了搜索摘要。' : '本次回答取证使用了网页正文。'}</p>
            <p className="web-source-time">取证时间：{formatFetchedAt(source.fetched_at)}</p>
            <a className="button button-primary" href={resource.url} target="_blank" rel="noopener noreferrer">打开来源网页</a>
          </div> : null}
    </div>}
    <div className="evidence-footer">原文与回答，放在一起看。</div>
  </aside>
}
