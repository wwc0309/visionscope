/** Public wire contracts; internal traces and local resource paths stay server-side. */
export interface WorkspaceDocument { doc_id: string; display_name: string; active_build_id: string | null }
export interface IngestResult {
  status: 'published' | 'failed'
  doc_id: string | null
  build_id: string | null
  job_id: string | null
  reused: boolean
  pages: number
  chunks: number
  tables: number
  preparation_status: string | null
  error_code: string | null
}
export type SourceReference = {
  source_kind: 'document'; doc_id: string; build_id: string; page_id: string
  page_number: number; bbox_norm: [number, number, number, number]; region_id: string | null
} | {
  source_kind: 'web'; web_id: string; title: string; url: string; content_kind: string; fetched_at: string
} | { source_kind: 'user_image'; image_id: string }
export interface AnswerReference { evidence_id: string; sources: SourceReference[] }
export interface AnswerResponse {
  query_id: string
  execution_status: 'ok' | 'degraded'
  answer_status: string
  answer: string
  references: AnswerReference[]
  missing: string[]
  conflicts: string[]
  technical_warnings: string[]
}
export interface QueryRequest {
  question: string
  doc_ids: string[]
  source_mode: 'local_only' | 'web_allowed'
  image_id?: string
  public_queries: string[]
}

/** Query identity and zero-based source index always refer to an actually returned reference. */
export interface ReferenceSelection {
  queryId: string
  evidenceId: string
  sourceIndex: number
  source: SourceReference
  label: string
}
export type ReferenceView = 'page' | 'source'
export type ReferenceResource = { kind: 'image'; blob: Blob } | { kind: 'web'; url: string }
