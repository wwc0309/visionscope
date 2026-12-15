# 公共数据契约与状态

以V5.1设计约定为基础，已随实现补充；导航说明更新于2026-12-04。字段采用snake_case，ID为不透明字符串；时间为带时区的ISO 8601，持久化推荐UTC；页面编号从1开始，网格行列内部从0开始。下列定义为规范对象及模块协作约定，具体构造接口以对应实现为准。

操作指南见[文档导航](README.md)。下表解释公共字段语义；具体构造参数以[src/visionscope/domain](../src/visionscope/domain/)中的数据类为准，HTTP序列化和输入限制见[服务接口](service-api.md)。模块验收目标不代表所有环境已有实测结果。

## 1. 基本约束

- 规范对象只含可序列化数据/资源引用，不携带tensor、SDK对象、数据库游标或HTTP请求。
- 文档名用于显示。`doc_id`表示逻辑文档，`build_id`固定一份文件及解析/嵌入配置，`chunk_id`标识构建内证据。
- 图像、原文件和快照通过`asset_id`读取，客户端不指定任意本机路径。坐标统一提供`bbox_norm=[left,top,right,bottom]`，基于经过显示旋转后的整页/整图，取值0—1；另保留原坐标及变换以便核对。
- 每一事实表示保留来源；`None`表示缺失/未知，显式数值0保持0；模型生成描述不能冒充原始文字。
- 建库质量、证据状态和请求技术状态分别记录，不能共用一个“confidence”或一个布尔值。

## 2. 建库对象

| 对象 | 必需字段/约定 | 生产者 |
|---|---|---|
| `SourceMetadata` | `display_name, media_type, content_hash, size_bytes`；入库初检结果，摘要为完整内容的SHA-256 | infrastructure |
| `StoredAsset` | `asset_id, metadata`；原文件保存结果，其中metadata为SourceMetadata，不携带本地路径 | infrastructure |
| `SourceFile` | `doc_id, build_id, asset_id, display_name, content_hash, media_type` | knowledge |
| `NativeTextBlock` | `text, bbox_native, bbox_norm`；保留PyMuPDF未旋转页面原框，归一化框对应显示方向的可见整页 | infrastructure |
| `PdfPageText` | `page_number, width, height, rotation, text, text_blocks, page_asset_id, image_width, image_height, native_to_display`；宽高为显示方向的PDF点，页图宽高为像素；六参数矩阵保留原坐标到显示坐标的变换；后续转为完整页面/区域记录 | infrastructure |
| `NativeTextQuality` | `status, char_count, suspicious_char_count, suspicious_ratio, reason_codes`；status为empty/usable/suspect，表示字符检查状态，不表示语义正确率或OCR需求；统计排除空白 | ingestion |
| `PdfTextQuality` | `page_number, text_quality, block_qualities`；页级与逐块检查结果并存，块结果与输入text_blocks顺序一一对应 | ingestion |
| `LayoutRegion` | `detection_index, region_type, raw_label, bbox_pixels, bbox_norm, layout_score`；检测输出序号不是阅读顺序，原像素框保留，归一化框裁到可见页图；未知标签保留，缺分为None | infrastructure |
| `BuildContext` | `build_id, workspace_ref, parser_profile, index_profile, schema_version` | knowledge |
| `PageTransforms` | `native_to_display, display_to_pixels`；各为六参数仿射矩阵，像素比例使用实际页图宽高计算 | ingestion |
| `PageRecord` | `page_id, doc_id, build_id, page_number, width, height, display_rotation, page_asset_id, image_width, image_height, transforms, native_text, text_blocks, quality`；PDF宽高为显示方向PDF点，图像宽高为像素；quality为PdfTextQuality，逐块结果对应text_blocks | ingestion |
| `RegionQuality` | `layout_score, native_block_qualities, reading_order_status, reading_order_reasons`；顺序状态为pending/heuristic/review，默认pending；与模型分数分开记录 | ingestion |
| `RegionRecord` | `region_id, page_id, region_type, bbox_norm, order_index, text, asset_id, provenance, quality, native_block_indices, raw_label, bbox_pixels, parent_region_id`；几何顺序推定时写order_index，有歧义为None；parent为唯一最小空间包含框，不等于语义归属；text为关联原生候选 | ingestion |
| `OCRLine` | `line_index, text, confidence, polygon_norm, bbox_norm`；文字识别分数与版面分数分开，位置基于显示整页，line_index不保证阅读顺序 | infrastructure |
| `RegionTranscription` | `region_id, status, native_text, ocr_lines, selected_text, selected_source, low_confidence_line_indices, reason_codes`；status为agreed/ocr_only/native_only/conflict/review/empty；未选定文字时selected_text/source为None，保留两路材料 | ingestion |
| `TableGridCell` | `row_index, col_index, rowspan, colspan, raw_text, bbox_norm, issues`；结构恢复草稿，合并格只保存一份，空字符串不转0 | infrastructure |
| `TableGrid` | `grid_id, page_id, region_id, row_count, col_count, bbox_norm, cells, asset_id, provenance, parse_status, issues, raw_html, structure_score, warnings`；原生/视觉结构共同草稿，适配器输出unchecked，业务检查为parsed/partial；视觉结构不生成格值，HTML及结构分数独立保留 | infrastructure/ingestion |
| `EvidenceChunk` | `chunk_id, doc_id, build_id, page_id, kind, retrieval_text, source_refs, asset_ids, title_path, parent_table_id, row_range, quality, token_count, tokenizer_profile, text_range, primary_region_id`；不适用字段可空 | ingestion |
| `TextSelection` | `status, selected_text, selected_source, low_confidence_line_indices, reason_codes`；区域与单元格共用的核对决策 | ingestion |
| `DocumentSourceRef` | `doc_id, build_id, page_id, page_number, bbox_norm, region_id?, table_id?, cell_id?, source_kind=document`；文档证据位置 | domain |
| `TableRecord` | `table_id, doc_id, build_id, page_ids, region_refs, crop_asset_ids, raw_html, cells, header_paths, row_count, col_count, header_row_count, row_key_column, title, unit_notes, continuation_links, parse_status, issues, unassigned_ocr_lines, column_units, structure_score, warnings, completeness, schema_status, schema_evidence`；声明单位和未分配OCR保留 | ingestion |
| `TableSchemaEvidence` | `field, value, cell_ids, rule`；配置建议的物理格依据和规则，单位值为“列索引:单位” | ingestion |
| `TableSchemaProposal` | `table_id, header_row_count, row_key_column, column_units, evidence, issues, status`；status为candidate/review/unresolved，无歧义候选可由构建入口按规则采用并记heuristic，不覆盖显式配置 | ingestion |
| `CellRecord` | `cell_id, table_id, row_index, col_index, rowspan, colspan, role, header_path, row_key, raw_text, native_text, ocr_lines, selection, normalized_value, unit, declared_unit, value_status, source_refs, issues`；role为unassigned/header/row_key/data，value_status为value/text/missing/unknown/conflict/review | ingestion |
| `TableSchemaConfig` | `header_row_count, row_key_column, column_units, title, unit_notes`；按选定grid_id应用的显式配置 | application/ingestion |
| `TableChunkingResult` | `chunks, skipped_ranges`；超限行组范围单独返回，其余块保留 | ingestion |
| `TablePreparationIssue` | `code, stage, severity, grid_id?, detail`；技术错误不伪装成无结构 | ingestion |
| `TablePreparationResult` | `region_id, tables, chunks, transcription, candidate_grids, selected_backend, status, execution_status, issues, skipped_ranges`；含每表视觉块及原材料 | ingestion |
| `TableContinuationCandidate` | `previous_table_id, next_table_id, reasons, status`；candidate/ambiguous，尚非已确认计算关系 | ingestion |
| `TextChunkingResult` | `chunks, status, issues, unrepresented_ranges`；保留原文未编码字符范围与review/empty/deferred状态 | ingestion |
| `ProsePreparationResult` | `chunks, region_results, duplicate_links`；单页逐区域正文结果，不跨区域拼接 | ingestion |
| `RegionAssociation` | `source_region_id, target_region_id, kind, status, reasons`；caption_of/ocr_from/duplicate_of关系，几何候选与实际复用分开 | ingestion |
| `PreparationIssue` | `code, stage, severity, page_id?, region_id?, detail, source_range?, table_id?`；技术错误、识别未知与未编码范围分别记录 | ingestion |
| `PreparedDocument` | `source, context, pages, regions, transcriptions, tables, chunks, assets, associations, title_sources, candidate_grids, continuations, issues, quality, execution_status`；同build的完整准备交付，不代表索引已发布 | ingestion |
| `PreparedReceipt` | `build_id, content_hash, page_count, region_count, table_count, chunk_count, reused, format_version`；表示规范草稿已保存，不等于可查询版本 | knowledge/infrastructure |
| `EncodingSpace` | `space_id, model_id, model_revision, dimension, normalized, preprocess_profile`；固定模型与预处理身份，CLIP文字/图像共享 | infrastructure/domain |
| `EncodingBatch` | `space, modality, vectors, token_counts`；与输入同序，图像token_counts为空 | infrastructure |
| `ChunkEmbedding` | `chunk_id, space_id, modality, vector, asset_id?`；内存向量与来源块映射，后续索引负责持久化 | knowledge |
| `EncodedDocument` | `build_id, spaces, embeddings`；同构建的编码交付，不表示已发布 | knowledge |
| `IndexReceipt` | `build_id, content_hash, vector_count, keyword_chunk_count, reused, format_version`；索引草稿保存凭据 | knowledge/infrastructure |
| `IndexHit` | `build_id, chunk_id, score, space_id?, asset_id?`；单路候选，原始分数仅路内比较 | infrastructure |

`provenance`可为native_text、ocr、human、model_caption、derived等，附组件/模型版本。OCR识别与版面检测分数放各自的`quality`子字段，缺分记空，不固定填0.9。

表格合并单元格只保存一个值对象，通过span表示覆盖范围；下游不能把它复制成多个独立加数。`normalized_value`用Decimal可往返的字符串表示，单位和原文同时保留。网格内部0基索引与文档1基页码不得混用。

TableRecord.schema_status为explicit/heuristic/unresolved，记录配置采用方式；schema_evidence保存格级依据。中间核对记录的role为unassigned，不能直接分块。warnings为提示，issues为解析/配置问题；completeness为complete/uncertain，指网格集合完整性，不保证格值语义。局部格问题不自动阻断其他关系明确的格，但集合不完整时不能据局部值推断完整总计。

EvidenceChunk.kind包含table_rows与table_image。table_image没有真实文字时retrieval_text为空、token_count为0，仅供图像编码；不得用通用占位词填充文本索引。image_only的TableRecord行列为0、无单元格且completeness=uncertain。技术错误在区域结果execution_status=degraded及issues中记录，原截图保留。

EvidenceChunk.row_range为0基左闭右开；token_count由声明tokenizer_profile的完整输入计数得到。表格块携带来源、截图、表头和单位，原TableRecord仍是计算底稿。

正文kind为text，text_range是选定原文中的0基左闭右开字符范围，不含重复标题前缀，也非PDF字节/字形坐标；页面来源仍定位到区域框。标题前缀计入完整长度；正文重叠可减少，不能因重叠而停止覆盖新内容。不同来源的相同文字不按字符串合并。

EvidenceChunk.primary_region_id标识块主体；附加标题和图注引用不改变主体字符范围。kind还包含title/caption辅助文字、image普通图片、region_image待处理区域及page_image完整页图。RegionRecord内部page/native_fallback类型分别表示页图保底和未匹配原生恢复材料，不冒充模型检测类别。无真实文字的视觉块为空文本，仅供图像编码。

`NativeTableGrid`为`TableGrid`的兼容类型名，原生入口保持不变。视觉结构HTML只用于恢复行列和跨度，格内文字来自OCR；结构分数不代表格值准确率。OCR与视觉格框通过相同的实际裁图像素原点恢复到显示整页坐标。

## 3. 构建、任务与快照

离线建库采用domain.ingestion的IngestRequest(file_path/target_doc_id/expected_active_build_id)、IngestJob(job_id/build_id/status/stage/error_code)、IngestResult(status/doc_id/build_id/job_id/reused/pages/chunks/tables/preparation_status/error_code)。stage为registered/parsing/indexing/publishing，status为running/succeeded/failed/interrupted。IngestWorkflow只在发布提交后交付published；SqliteIngestJobs按构建互斥并持久保留尝试，显式确认进程停止后才能将遗留任务标interrupted。见[离线验证](./offline-validation.md)。

已接入domain.knowledge：PublishedBuild保存doc/build、index_profile及材料/索引摘要；PublicationReceipt包含build/attempt_id/reused；KnowledgeSnapshot包含snapshot_id/builds/opened_at/access_scope。PublicationStore与SnapshotReader负责发布及登记视图读取，详见[发布与快照](./publication-snapshots.md)。PublicationConflictError表示预期活动版本冲突，DocumentNotReadyError表示尚无发布资料，访问越界使用PermissionError。

构建状态：`queued → parsing → indexing → validating → published`，失败进入`failed`，进程中断可标`interrupted`。中断/失败重试建立可核查attempt，不能直接跳published。发布后文档活动指针指向该构建；`active`不是第二套构建状态。

区域/表格解析状态：`parsed | partial | image_only | failed`。即使parsed，仍须针对所需单元格检查数值和关系；构建可包含partial区域，但必需索引产物不齐时不能静默正常发布。

`BuildResult`含`doc_id, build_id, job_id, build_status, reused, counts, quality, errors`。任务`JobRecord`另有`job_status=queued|running|succeeded|failed|interrupted`和阶段进度，API从它读取排队情况，不把排队状态当索引已可查。

`KnowledgeSnapshot`含`snapshot_id, builds[{doc_id,build_id}], index_profile_ids, opened_at, access_scope`。查询全程固定build集合，缓存也以该集合和配置为键。模型/索引版本不兼容时拒绝使用或显式降级，不能混合向量空间。

## 4. 查询与候选

当前domain.querying实现QueryRequest(question/doc_ids/source_mode/image_id/public_queries)、QueryLimits(model_calls/search_calls/fetch_calls/supplements/timeout_seconds)、StageEvent与QueryTrace；后者记录快照/构建/材料、各调用计数、阶段、警告、用量、实际外发词和补取词。请求不携带权限，access_scope与owner_ref来自可信应用。

QueryPlanner规则外可请求受限模型计划，仍使用现有QueryPlan和validate_query_plan；跨表唯一选格在workflow中形成可检查RequirementBinding，不将歧义来源自动挑成唯一表。HybridRetriever增加经过应用授权的query_image_asset_id，CLIP用image分支。见[查询实现](./query-workflow.md)。

比例扩展：PlannedOperation白名单加入ratio/growth_rate/decrease_rate/percentage_points，均要求两个有序输入；result_unit按操作限制为1/倍/%/百分点或默认值，与EvidenceRequirement.requested_unit（原格换算）分开。CalculationEvidence继续保存输入换算、输出单位、公式/舍入及分母错误码。详见[全部表格计算](./table-tools-guide.md)。

集合扩展：PlannedOperation增加collection_scope(selected/table)，白名单加入sum/average/min/max；RequirementBinding将需求限定到候选TableRef，TableToolResult保存bindings。CalculationEvidence增加collection_scope/rounding/extreme_operand_ids，分别记录集合范围、平均舍入及并列极值。详见[跨表与集合](./table-collections.md)。

domain.calculations新增TableRef、ResolvedCell、OperandResolution、ValueConversion、CalculationEvidence、TableToolResult。需求状态ok/missing/ambiguous/conflict/review，操作状态ok/blocked；原格和换算链与快照身份共同保存，不将blocked值填0。当前操作lookup及同表difference，详见[表格计算](./table-calculation.md)。

已接入domain.planning：TextMention(text/start/end)、EvidenceRequirement(requirement_id/subject/metric/canonical_metric/period/requested_unit)、PlannedOperation(operation/operand_ids)、QueryPlan(question/source_mode/requirements/operations/status/issues/planner_profile)。validate_query_plan校验问题原文引用和受限操作，状态为ready/needs_planning/needs_clarification，与最终证据充分性状态分开。见[需求规划](./query-planning.md)。

关联交付新增RelatedChunks(anchor/relations/issues)、ExpansionProfile(max_anchors=3/max_added_chunks=6)、EvidenceLink(锚点/目标身份、relation及already_retrieved)、ExpansionTrace(锚点/新增数量/issues)和ExpandedRetrievalResult(ranked/added/links/traces/profile)。新增材料不虚构检索或重排分数，已有候选只记录关系。见[关联取证](./evidence-expansion.md)。

重排交付新增RerankBatch(model_profile/scores/token_counts/statuses)、RerankedCandidate(candidate/score/token_count)及RankedRetrievalResult(initial/text/unscored_text/visual/reranker_profile)。RetrievalProfile增加rerank_top_k=20、visual_region_k=8/visual_page_k=2；两池总和与clip_top_k一致。RouteMatch增加pool/pool_rank，分别记录视觉池及原池内名次，RRF rank使用配额后的单渠道有效名次。

已接入domain.retrieval：RetrievalProfile记录15/20/10及RRF常数/权重；RouteMatch记录路名、有效名次、原分数及融合贡献；RouteTrace记录请求/返回/去重数量、空间/耗时/状态；RetrievalCandidate保存实际EvidenceChunk、rrf_score及matches；RetrievalResult绑定snapshot_id、候选、轨迹与配置。初召回经CandidateRanker形成RankedRetrievalResult，保留initial、text、unscored_text、visual和reranker_profile，随后进入关联取证与证据准备；见[重排流程](reranking.md)。

`QueryRequest`：`question, doc_ids, user_image_asset_id?, source_mode, profile_id?`。`source_mode`只有`local_only|web_allowed`；联网默认关闭。doc_ids是明确选择，空列表不会自动变为全库。local_only至少有选定文档或待分析用户图；web_allowed允许无本地文档的公开资料查询。配置profile必须是服务允许的名称，不能任意注入远程地址。

`QueryContext`：`query_id, snapshot, user_assets, budget, deadline, trace_ref`。查询附图作为本次资产读取，不自动进入长期文档库。

`QueryPlan`：`subquestions, operation?, selectors, requirements, ambiguity, web_need`。每个requirement包含`requirement_id, description, kind, selectors, required`；kind包括text_fact、table_cell、image、web。规划不确定时保留歧义，不把模型猜测的字段当已证实事实。

`RetrievalResult`：`candidates, stage_trace, route_status`。每个`Candidate`含`evidence_id, source_refs, representation, retrieval_text, asset_ids, table_ref?, route_hits[{route,rank,score,space_id?}], fused_rank, text_rerank_score?, group_refs`。视觉/文本分数只在其适用空间解释，不能把不同分数当同一概率。

`SourceRef`：`source_kind=document|user_image|web|calculation`，配相应身份。文档引用含doc/build/page、bbox及可选table/cell；网页引用含web_id、URL、标题、日期及具体片段；计算引用连接计算和原操作数。source_ref必须可沿用到最终展示，不能只有一段失去出处的文本。

## 5. 工具结果

当前domain.web实现SearchHit(url/title/snippet/published_at)、WebEvidence(source/text/extraction_status)、WebResult(evidence/queries/warnings)。WebSourceRef记录web_id/url/title/fetched_at/content_kind/content_hash/published_at/source_kind；UserImageSourceRef只记录image_id与source_kind。图像登记保留会话/有效期，来源记录不携带访问权限或本地路径。

`ToolResult`共同外壳为`tool_name, status=ok|partial|failed, evidence, missing, conflicts, errors, usage`。无结果与超时分别记录。

`CalculationEvidence`：`calculation_id, operation, value, unit, operands[{raw,normalized,unit,source_refs}], formula, constraints_checked`。输入选择失败时不提供伪造value。公式对应受支持操作，可程序重放。

`WebEvidence`：`web_id, url, title, published_at?, fetched_at, content_kind=snippet|fulltext, text, content_hash, snapshot_asset_id?, extraction_status, query_ref`。无正文时可以保留搜索摘要，但必须标snippet。按本次查询保存有限回放材料，不默认加入文档索引。

## 6. 最终材料、判定与回答

EvidenceGroup.sources与EvidenceImage.sources扩为文档/网页/附图来源联合类型。EvidenceDecision新增可选semantic，保存SemanticAssessment(bundle_id/revision/content_hash/findings/model_profile)；finding为target/status/evidence_ids/quotes/missing，question支持partial状态且missing必须列出缺失子问；原子operation_N不使用partial。quote保存实际证据ID和逐字原文，图片quote为空。允许目标由规则状态确定，不能用模型覆盖明确工具阻断；合并后仍按当前bundle版本校验。

domain.responses当前实现AnswerClaim(claim_id/target/text/evidence_ids/kind)、AnswerReference(evidence_id/sources)、AnswerResponse(query_id/execution_status/answer_status/answer/claims/references/missing/conflicts/technical_warnings/bundle_id/bundle_revision)、ErrorResponse(query_id/code/message/retryable/execution_status)及QueryResult(response/trace)。引用只来自实际入选材料；响应与内部trace分开交付。

当前domain.context实现EvidenceBudget(context_tokens/output_reserve/max_text_groups/max_images)、EvidenceGroup(evidence_id/kind/text/sources/table_keys)、EvidenceImage(evidence_id/asset_id/sources/required)、OperationSupport(operation_index/status/evidence_ids/reason)及EvidenceOmission(identity/reason)。EvidenceBundle实际字段为bundle_id/revision/snapshot_id/plan/groups/images/supports/omitted/missing_required_images/system_text/input_text/input_tokens/counter_profile/budget/content_hash。EvidenceDecision为bundle_id/revision/content_hash/status/supported_operations/missing_operations/conflict_operations/uncertain_operations/reasons。

TableToolResult增加table_refs与decimal_places，支持同快照确定性重放；规则判定只引用实际入选的完整组。语义评估、网页和用户图沿同一材料版本接入。见[最终证据与规则充分性](./evidence-bundle.md)。下列items/input_manifest等为总体职责约定，现有实现由上述精确文本、图片与来源字段承载。

`EvidenceBundle`：`bundle_id, revision, items, groups, input_manifest, budget_report`。每个item包含`evidence_id, content, image_asset_ids, source_refs, role, provenance`；角色区分原始资料、用户图、派生计算和辅助描述。input_manifest明确实际可见文本与图片及处理配置。改变材料就递增revision并重新判定。

`EvidenceDecision`：`bundle_id, bundle_revision, answer_status, supported_requirements, missing, conflicts, uncertainties, supplement_hint`。answer_status为`sufficient|partial|insufficient|conflict|uncertain`；规则已确定的缺项/冲突不能被模型覆盖。

`AnswerResponse`：`query_id, execution_status=ok|degraded, answer_status, answer, claims, references, missing, conflicts, technical_warnings`。每个claim含`claim_id,text,evidence_ids,calculation_id?`。references只列实际使用的可访问来源。回答必须对应本次bundle和decision，不允许引用未提供的候选。

完全技术失败使用`ErrorResponse={query_id?, execution_status:failed, error:{code,message,retryable}}`，不伪装为insufficient。若部分证据可用则可返回AnswerResponse并标degraded/具体警告。响应不公开密钥、内部路径和模型隐藏推理。

## 7. 调用预算与错误

首版默认：每问模型请求最多6次（覆盖规划、最多两轮充分性评估、回答与主张核对）；定向补取最多1轮；网页搜索最多2条查询、正文最多3页。预算是初始配置，不代表质量最优。模型规划/评估/生成/修复及网络重试都计入同一query ledger。适配器不藏额外自动重试；OCR/建库描述另有任务预算。

错误统一含`code, component, message, retryable, source_refs?`。代码至少覆盖INVALID_REQUEST、SOURCE_NOT_FOUND、BUILD_NOT_READY、PARSE_FAILED、INDEX_INCOMPATIBLE、DEPENDENCY_UNAVAILABLE、MODEL_TIMEOUT、RATE_LIMITED、CONTEXT_TOO_LARGE、TOOL_INPUT_MISSING、UNIT_MISMATCH、CONFLICTING_VALUES、DIVISION_BY_ZERO、WEB_UNAVAILABLE。业务缺项和工具错误可进入有限回答，不一律变成服务器异常。

## 8. 演进规则

契约带schema_version；已有持久化字段改变语义需迁移或新建构建。新增可选字段应有缺省行为。每次跨模块修改同时更新本文件与相关模块规格，并用一条建库/查询契约样例验证交接；无需为装饰性字段写重复测试。
