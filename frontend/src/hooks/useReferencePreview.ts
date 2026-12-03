import { useEffect, useRef, useState } from 'react'
import type { ReferenceResource, ReferenceSelection, ReferenceView } from '../api/contracts'

type DisplayResource = { kind: 'image'; url: string } | { kind: 'web'; url: string }
type PreviewState = { key: string; status: 'loading' | 'ready' | 'error'; resource?: DisplayResource; error?: string }
type Loader = (selection: ReferenceSelection, view: ReferenceView, signal: AbortSignal) => Promise<ReferenceResource>

/** One preview request owns one object URL; switching sources cancels and releases both.
 * Request keys hide a previous image immediately, before the next effect runs, so a
 * newly selected bounding box is never drawn on the previous source's image.
 */
export function useReferencePreview(load: Loader) {
  const [selection, setSelection] = useState<ReferenceSelection | null>(null)
  const [view, setView] = useState<ReferenceView>('page')
  const [revision, setRevision] = useState(0)
  const [state, setState] = useState<PreviewState | null>(null)
  const loaderRef = useRef(load)
  useEffect(() => { loaderRef.current = load }, [load])
  const key = selection ? JSON.stringify([selection.queryId, selection.evidenceId, selection.sourceIndex, view, revision]) : ''

  useEffect(() => {
    if (!selection) return
    const controller = new AbortController()
    let objectUrl = ''
    setState({ key, status: 'loading' })
    void loaderRef.current(selection, view, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (result.kind === 'image') objectUrl = URL.createObjectURL(result.blob)
      const resource: DisplayResource = result.kind === 'image' ? { kind: 'image', url: objectUrl } : { kind: 'web', url: result.url }
      setState({ key, status: 'ready', resource })
    }).catch(cause => {
      if (!controller.signal.aborted) setState({ key, status: 'error', error: cause instanceof Error ? cause.message : '来源读取失败。' })
    })
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [key, selection, view])

  const current = state?.key === key ? state : null
  return {
    selection, view, resource: current?.resource, error: current?.error,
    status: selection ? current?.status ?? 'loading' : 'idle',
    select: (item: ReferenceSelection) => { setView(item.source.source_kind === 'document' ? 'page' : 'source'); setSelection(item) },
    setView, retry: () => setRevision(value => value + 1),
    clear: () => { setSelection(null); setState(null); setView('page') },
    imageFailed: () => setState(previous => previous?.key === key
      ? { key, status: 'error', error: '来源图片无法解码，请重新加载或检查资源。' } : previous),
  }
}
