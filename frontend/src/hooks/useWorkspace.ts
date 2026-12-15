import { useEffect, useRef, useState } from 'react'
import { ApiError, listDocuments, queryDocuments, readReference, registerImage, uploadDocument, type UploadTarget, validateFile } from '../api/client'
import type { IngestResult, QueryRequest, WorkspaceDocument } from '../api/contracts'
import type { ReferenceSelection, ReferenceView } from '../api/contracts'

export type ConnectionStatus = 'disconnected' | 'loading' | 'connected' | 'error'
export type WorkspaceOperation = 'upload' | 'image' | 'query' | null
export interface UploadOutcome { result: IngestResult; refreshed: boolean }

/** Own credentials and the workspace's single foreground operation in memory.
 * Disconnect/reconnect aborts browser waits and increments sessionId so conversation
 * state cannot cross workspace credentials. The server may finish a synchronous task.
 */
export function useWorkspace() {
  const [status, setStatus] = useState<ConnectionStatus>('disconnected')
  const [documents, setDocuments] = useState<WorkspaceDocument[]>([])
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [error, setError] = useState('')
  const [operation, setOperation] = useState<WorkspaceOperation>(null)
  const [sessionId, setSessionId] = useState(0)
  const tokenRef = useRef('')
  const requestRef = useRef<AbortController | null>(null)
  const busyRef = useRef(false)

  useEffect(() => () => { requestRef.current?.abort(); tokenRef.current = '' }, [])

  function clearSession(next: ConnectionStatus, message = '') {
    requestRef.current?.abort()
    requestRef.current = null
    tokenRef.current = ''
    busyRef.current = false
    setOperation(null)
    setDocuments([])
    setSelectedIds([])
    setError(message)
    setStatus(next)
    setSessionId(value => value + 1)
  }

  function receiveDocuments(items: WorkspaceDocument[], selectId?: string | null) {
    setDocuments(items)
    const available = new Set(items.filter(item => item.active_build_id !== null).map(item => item.doc_id))
    setSelectedIds(previous => [...new Set([...previous, ...(selectId ? [selectId] : [])])].filter(id => available.has(id)))
  }

  async function load(token: string, reconnect: boolean): Promise<boolean> {
    if (!reconnect && busyRef.current) return false
    if (reconnect) clearSession('loading')
    requestRef.current?.abort()
    const controller = new AbortController()
    requestRef.current = controller
    setStatus('loading')
    setError('')
    try {
      if (!token) throw new ApiError('请输入工作区令牌。')
      const items = await listDocuments(token, controller.signal)
      if (controller.signal.aborted) return false
      tokenRef.current = token
      receiveDocuments(items)
      setStatus('connected')
      return true
    } catch (cause) {
      if (controller.signal.aborted) return false
      clearSession('error', cause instanceof Error ? cause.message : '连接失败，请重新连接工作区。')
      return false
    }
  }

  /** Ref-based exclusion also covers two clicks before React has rendered disabled controls. */
  async function perform<T>(kind: Exclude<WorkspaceOperation, null>, task: (token: string, signal: AbortSignal) => Promise<T>) {
    if (busyRef.current) throw new ApiError('工作区正忙，请等待当前任务完成。')
    if (status !== 'connected' || !tokenRef.current) throw new ApiError('请先连接工作区。')
    requestRef.current?.abort()
    const controller = new AbortController()
    requestRef.current = controller
    busyRef.current = true
    setOperation(kind)
    try {
      return await task(tokenRef.current, controller.signal)
    } catch (cause) {
      if (!controller.signal.aborted && cause instanceof ApiError && [401, 403].includes(cause.status ?? 0)) {
        clearSession('error', cause.message)
      }
      throw cause
    } finally {
      if (requestRef.current === controller) {
        busyRef.current = false
        setOperation(null)
      }
    }
  }

  async function upload(file: File, target?: UploadTarget): Promise<UploadOutcome> {
    const invalid = validateFile(file, 'document')
    if (invalid) throw new ApiError(invalid)
    return perform('upload', async (token, signal) => {
      const result = await uploadDocument(token, file, signal, target)
      try {
        const items = await listDocuments(token, signal)
        receiveDocuments(items, result.status === 'published' ? result.doc_id : null)
        return { result, refreshed: true }
      } catch (cause) {
        if (signal.aborted) throw cause
        if (cause instanceof ApiError && [401, 403].includes(cause.status ?? 0)) clearSession('error', cause.message)
        // A failed list refresh must not turn an already published build into an upload failure.
        return { result, refreshed: false }
      }
    })
  }

  async function ask(body: QueryRequest, image: File | null) {
    if (image) {
      const invalid = validateFile(image, 'image')
      if (invalid) throw new ApiError(invalid)
    }
    return perform(image ? 'image' : 'query', async (token, signal) => {
      const imageId = image ? await registerImage(token, image, signal) : undefined
      if (signal.aborted) throw new DOMException('Request aborted', 'AbortError')
      setOperation('query')
      return queryDocuments(token, { ...body, ...(imageId ? { image_id: imageId } : {}) }, signal)
    })
  }

  function toggleDocument(id: string) {
    if (busyRef.current || status !== 'connected' || !documents.some(item => item.doc_id === id && item.active_build_id !== null)) return
    setSelectedIds(previous => previous.includes(id) ? previous.filter(value => value !== id) : [...previous, id])
  }

  /** Preview reads do not occupy the model/ingest slot; the preview owner supplies cancellation. */
  async function preview(selection: ReferenceSelection, view: ReferenceView, signal: AbortSignal) {
    if (!tokenRef.current) throw new ApiError('请先连接工作区。')
    try {
      return await readReference(tokenRef.current, selection, view, signal)
    } catch (cause) {
      if (!signal.aborted && cause instanceof ApiError && cause.status === 401) clearSession('error', cause.message)
      throw cause
    }
  }

  return { status, documents, selectedIds, error, operation, sessionId, upload, ask, preview,
    connect: (token: string) => load(token.trim(), true), refresh: () => load(tokenRef.current, false),
    disconnect: () => clearSession('disconnected'), toggleDocument }
}
