import type { AnswerResponse, IngestResult, QueryRequest, SourceReference, WorkspaceDocument } from './contracts'
import type { ReferenceResource, ReferenceSelection, ReferenceView } from './contracts'
export type { WorkspaceDocument } from './contracts'

export class ApiError extends Error {
  constructor(message: string, public readonly status?: number) {
    super(message)
    this.name = 'ApiError'
  }
}

type RecordValue = Record<string, unknown>
const record = (value: unknown): value is RecordValue => typeof value === 'object' && value !== null && !Array.isArray(value)
const text = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
const nullableText = (value: unknown): value is string | null => value === null || text(value)
const strings = (value: unknown): value is string[] => Array.isArray(value) && value.every(item => typeof item === 'string')
const integer = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0

/** Reject unexpected or duplicate records rather than showing an empty library. */
function parseDocuments(value: unknown): WorkspaceDocument[] {
  if (!record(value) || !Array.isArray(value.documents)) {
    throw new ApiError('服务返回了无法识别的文档列表，请核对后端地址与版本。')
  }
  const ids = new Set<string>()
  return value.documents.map((item: unknown) => {
    if (!record(item) || !text(item.doc_id) || !text(item.display_name)
        || !nullableText(item.active_build_id) || ids.has(item.doc_id)) {
      throw new ApiError('文档记录不完整或身份重复，请检查后端文档登记。')
    }
    ids.add(item.doc_id)
    return { doc_id: item.doc_id, display_name: item.display_name, active_build_id: item.active_build_id }
  })
}

/** Permit explicit HTTP(S) navigation without URL credentials. */
export function safeWebUrl(value: string): string | undefined {
  try {
    const url = new URL(value)
    if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password) return url.href
  } catch { /* Invalid sources remain non-navigable. */ }
}

/** Preserve page coordinates and source identity for the authorized preview integration. */
function parseSource(value: unknown): SourceReference {
  if (record(value)) {
    if (value.source_kind === 'document' && text(value.doc_id) && text(value.build_id)
        && text(value.page_id) && integer(value.page_number) && value.page_number > 0
        && Array.isArray(value.bbox_norm) && value.bbox_norm.length === 4
        && value.bbox_norm.every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 1)
        && value.bbox_norm[0] <= value.bbox_norm[2] && value.bbox_norm[1] <= value.bbox_norm[3]
        && nullableText(value.region_id)) {
      return { source_kind: 'document', doc_id: value.doc_id, build_id: value.build_id,
        page_id: value.page_id, page_number: value.page_number,
        bbox_norm: value.bbox_norm as [number, number, number, number], region_id: value.region_id }
    }
    if (value.source_kind === 'web' && text(value.web_id) && typeof value.title === 'string'
        && text(value.url) && safeWebUrl(value.url) && text(value.content_kind) && text(value.fetched_at)) {
      return { source_kind: 'web', web_id: value.web_id, title: value.title, url: value.url,
        content_kind: value.content_kind, fetched_at: value.fetched_at }
    }
    if (value.source_kind === 'user_image' && text(value.image_id)) return { source_kind: 'user_image', image_id: value.image_id }
  }
  throw new ApiError('回答中的来源信息不完整，请重新查询或检查后端版本。')
}

/** Keep public display fields and validate provenance before rendering the answer. */
function parseAnswer(value: unknown): AnswerResponse {
  if (!record(value) || !text(value.query_id) || !['ok', 'degraded'].includes(String(value.execution_status))
      || !text(value.answer_status) || !text(value.answer) || !Array.isArray(value.references)
      || !strings(value.missing) || !strings(value.conflicts) || !strings(value.technical_warnings)) {
    throw new ApiError('服务未返回有效的回答，请核对后端响应。')
  }
  const ids = new Set<string>()
  const references = value.references.map((ref: unknown) => {
    if (!record(ref) || !text(ref.evidence_id) || ids.has(ref.evidence_id)
        || !Array.isArray(ref.sources) || ref.sources.length === 0) throw new ApiError('回答引用不完整或身份重复。')
    ids.add(ref.evidence_id)
    return { evidence_id: ref.evidence_id, sources: ref.sources.map(parseSource) }
  })
  return { query_id: value.query_id, execution_status: value.execution_status as AnswerResponse['execution_status'],
    answer_status: value.answer_status, answer: value.answer, references,
    missing: value.missing, conflicts: value.conflicts, technical_warnings: value.technical_warnings }
}

/** A publish acknowledgement is meaningful even when a subsequent list refresh fails. */
function parseIngest(value: unknown): IngestResult {
  if (!record(value) || !['published', 'failed'].includes(String(value.status))
      || !nullableText(value.doc_id) || !nullableText(value.build_id) || !nullableText(value.job_id)
      || typeof value.reused !== 'boolean' || !integer(value.pages) || !integer(value.chunks)
      || !integer(value.tables) || !nullableText(value.preparation_status) || !nullableText(value.error_code)
      || (value.status === 'published' && (!text(value.doc_id) || !text(value.build_id)))) {
    throw new ApiError('建库响应无法识别，请刷新文档库确认结果，勿直接重复上传。')
  }
  return { status: value.status as IngestResult['status'], doc_id: value.doc_id, build_id: value.build_id,
    job_id: value.job_id, reused: value.reused, pages: value.pages, chunks: value.chunks, tables: value.tables,
    preparation_status: value.preparation_status, error_code: value.error_code }
}

const queryFaultMessages: Record<string, string> = {
  ACCESS_DENIED: '当前范围内无法访问所选来源，请刷新文档库。',
  BUILD_NOT_READY: '所选文档尚无可查询构建，请刷新文档库。',
  SOURCE_NOT_FOUND: '所选来源不存在，请刷新文档库。',
  INVALID_REQUEST: '请提供有效问题及明确的文档、附图或联网范围。',
  INVALID_REQUEST_OR_MATERIAL: '请求或材料不符合约定，请调整问题或来源。',
  QUERY_TIMEOUT: '查询已超时，请缩小问题范围后重试。',
  DEPENDENCY_UNAVAILABLE: '查询组件未能完成可靠取证或回答，请检查模型与检索服务。',
  QUERY_COMPONENT_FAILED: '查询组件执行失败，请检查服务后重试。',
}

/** Same-origin requests carry credentials only in headers and never retry mutations.
 * FormData owns its boundary. Timing out stops waiting, not synchronous server work.
 */
async function request(token: string, path: string, signal: AbortSignal, options: {
  body?: FormData | QueryRequest; timeout?: number; allow422?: boolean
} = {}): Promise<unknown> {
  const deadline = AbortSignal.timeout(options.timeout ?? 12_000)
  const mutating = options.body !== undefined
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` }
  const isForm = options.body instanceof FormData
  if (mutating && !isForm) headers['Content-Type'] = 'application/json'
  try {
    const response = await fetch(path, {
      method: mutating ? 'POST' : 'GET', headers,
      body: isForm ? options.body as FormData : mutating ? JSON.stringify(options.body) : undefined,
      cache: 'no-store', redirect: 'error', signal: AbortSignal.any([signal, deadline]),
    })
    if (!response.ok && !(response.status === 422 && options.allow422)) {
      const messages: Record<number, string> = {
        400: '请求未被接受，请检查材料格式与输入。',
        401: '工作区令牌无效或已过期，请重新连接。',
        403: '当前令牌没有访问此工作区的权限。',
        404: '未找到所需接口或资源，请核对后端地址。',
        411: '上传缺少长度信息，请检查服务代理配置。',
        413: '文件超过服务接收上限，请减小文件后重试。',
        429: '工作区正忙，请等待当前任务完成后重试。',
        502: '暂时无法连接后端，请确认服务已启动。',
        503: '后端暂时不可用，请稍后重试。',
        504: mutating ? '等待服务超时，后端可能仍在处理；请确认任务状态后再重试。' : '后端响应超时，请稍后重试。',
      }
      throw new ApiError(messages[response.status] ?? '服务请求失败，请检查服务后重试。', response.status)
    }
    let body: unknown
    try { body = await response.json() } catch {
      throw new ApiError('服务未返回有效的 JSON，请核对后端地址。')
    }
    if (record(body) && body.execution_status === 'failed') {
      throw new ApiError(queryFaultMessages[String(body.code)] ?? '查询未能完成，请检查服务后重试。', response.status)
    }
    if (response.status === 422 && (!record(body) || body.status !== 'failed')) {
      throw new ApiError('请求不符合接口约定，请检查问题、文档或附图。', 422)
    }
    return body
  } catch (error) {
    if (signal.aborted) throw error
    if (deadline.aborted) throw new ApiError(mutating
      ? '等待结果超时，后端可能仍在处理；请确认任务状态后再重试。'
      : '连接超时，请确认后端可访问后重试。')
    if (error instanceof ApiError) throw error
    throw new ApiError(mutating
      ? '连接中断，任务结果尚未确认；请刷新文档库或检查服务后再重试。'
      : '无法连接工作区，请确认后端服务与网络连接。')
  }
}

/** Immediate local checks complement, rather than replace, server media validation. */
export function validateFile(file: File, purpose: 'document' | 'image'): string | null {
  const allowed = purpose === 'document' ? /\.(pdf|png|jpe?g)$/i : /\.(png|jpe?g)$/i
  if (!allowed.test(file.name)) return purpose === 'document' ? '请选择 PDF、PNG 或 JPEG 文件。' : '查询附图只支持 PNG 或 JPEG。'
  if (file.size === 0) return '文件为空，请选择有效文件。'
  if (file.size > (purpose === 'document' ? 100_000_000 : 10_000_000)) return purpose === 'document'
    ? '文档不能超过 100MB。' : '查询附图不能超过 10MB。'
  return null
}

export async function listDocuments(token: string, signal: AbortSignal) {
  return parseDocuments(await request(token, '/api/documents', signal))
}
export interface UploadTarget {
  targetDocId?: string | null
  expectedActiveBuildId?: string | null
}

/** Create a new logical document or replace a document version when targetDocId is specified. */
export async function uploadDocument(token: string, file: File, signal: AbortSignal, target?: UploadTarget) {
  const body = new FormData()
  body.append('file', file)
  if (target?.targetDocId) body.append('target_doc_id', target.targetDocId)
  if (target?.expectedActiveBuildId) body.append('expected_active_build_id', target.expectedActiveBuildId)
  return parseIngest(await request(token, '/api/upload', signal, { body, timeout: 600_000, allow422: true }))
}
/** Ignore asset/owner metadata; the next request only needs the registered image ID. */
export async function registerImage(token: string, file: File, signal: AbortSignal): Promise<string> {
  const body = new FormData()
  body.append('file', file)
  const value = await request(token, '/api/images', signal, { body, timeout: 60_000 })
  if (!record(value) || !text(value.image_id)) throw new ApiError('附图登记失败，未发起问答，请重新添加图片。')
  return value.image_id
}
/** Business evidence states are normal answers; failed execution is mapped to ApiError. */
export async function queryDocuments(token: string, body: QueryRequest, signal: AbortSignal) {
  return parseAnswer(await request(token, '/api/query', signal, { body, timeout: 150_000, allow422: true }))
}

/** Read an authorized image or web target, without putting bearer credentials in image URLs.
 * Explicit view confirmation prevents an older region-only backend from being used with
 * whole-page coordinates. Images remain browser-local blobs and are never persisted.
 */
export async function readReference(token: string, selection: ReferenceSelection, view: ReferenceView,
  signal: AbortSignal): Promise<ReferenceResource> {
  if (!/^query_[0-9a-f]{32}$/.test(selection.queryId) || !Number.isInteger(selection.sourceIndex) || selection.sourceIndex < 0) {
    throw new ApiError('引用身份无效，请重新查询后查看来源。')
  }
  const path = `/api/queries/${selection.queryId}/references/${encodeURIComponent(selection.evidenceId)}/${selection.sourceIndex}?view=${view}`
  const deadline = AbortSignal.timeout(20_000)
  try {
    const response = await fetch(path, { headers: { Authorization: `Bearer ${token}` },
      signal: AbortSignal.any([signal, deadline]), cache: 'no-store', redirect: 'error' })
    if (!response.ok) {
      const messages: Record<number, string> = {
        401: '工作区令牌无效或已过期，请重新连接。',
        403: '当前工作区无权访问该引用，或附图已过期。',
        404: '引用资源不存在或已被清理，请重新查询。',
        422: '来源接口不支持此预览方式，请更新后端。',
      }
      throw new ApiError(messages[response.status] ?? '来源读取失败，请稍后重试。', response.status)
    }
    if (selection.source.source_kind === 'web') {
      let body: unknown
      try { body = await response.json() } catch { throw new ApiError('网页来源响应无效。') }
      if (!record(body) || typeof body.url !== 'string' || !safeWebUrl(body.url)) throw new ApiError('网页来源地址无效。')
      return { kind: 'web', url: safeWebUrl(body.url)! }
    }
    if (selection.source.source_kind === 'document' && view === 'page'
        && response.headers.get('X-VisionScope-Source-View') !== 'page') {
      throw new ApiError('来源服务尚不支持整页预览，请更新后端后重试。')
    }
    if (response.headers.get('Content-Type')?.split(';')[0].trim() !== 'image/png') {
      throw new ApiError('来源未返回有效的 PNG 图片。')
    }
    const blob = await response.blob()
    if (!blob.size) throw new ApiError('来源图片为空，请重新查询。')
    return { kind: 'image', blob }
  } catch (cause) {
    if (signal.aborted) throw cause
    if (deadline.aborted) throw new ApiError('来源读取超时，请稍后重试。')
    if (cause instanceof ApiError) throw cause
    throw new ApiError('无法读取来源，请检查服务连接。')
  }
}
