# 公共数据契约与状态

2026-11-26，V5.1设计。字段采用snake_case，ID为不透明字符串；时间为带时区的ISO 8601，持久化推荐UTC；页面编号从1开始，网格行列内部从0开始。下列定义是模块协作协议，不是已存在的Python类或HTTP示例结果。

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
| `TableGridCell` | `row_index, col_index, rowspan, colspan, raw_text, bbox_norm`；结构恢复草稿，合并格只保存一份，空字符串不转0 | infrastructure |
| `NativeTableGrid` | `grid_id, page_id, region_id, row_count, col_count, bbox_norm, cells, asset_id, provenance, parse_status, issues`；原生表线候选，适配器输出unchecked，业务检查为parsed/partial；格值/表头/单位尚待规范化 | infrastructure/ingestion |
| `EvidenceChunk` | `chunk_id, doc_id, build_id, page_id, kind, retrieval_text, source_refs, asset_ids, title_path, parent_table_id, row_range, quality`；不适用字段可空 | ingestion |
| `TableRecord` | `table_id, doc_id, build_id, page_ids, region_refs, crop_asset_ids, raw_html, cells, header_paths, title, unit_notes, continuation_links, parse_status` | ingestion |
| `CellRecord` | `cell_id, table_id, row_index, col_index, rowspan, colspan, header_path, row_key, raw_text, normalized_value, unit, value_status, source_refs` | ingestion |
| `PreparedDocument` | 上述页/区域/块/表格清单、资源清单、构建级质量摘要与区域错误；必须属于同一build | ingestion |
| `EmbeddingRecord` | `chunk_id, space_id, model_revision, dimension, normalized, vector_ref`；space包含编码/预处理配置身份 | knowledge |

`provenance`可为native_text、ocr、human、model_caption、derived等，附组件/模型版本。OCR识别与版面检测分数放各自的`quality`子字段，缺分记空，不固定填0.9。

表格合并单元格只保存一个值对象，通过span表示覆盖范围；下游不能把它复制成多个独立加数。`normalized_value`用Decimal可往返的字符串表示，单位和原文同时保留。网格内部0基索引与文档1基页码不得混用。

## 3. 构建、任务与快照

构建状态：`queued → parsing → indexing → validating → published`，失败进入`failed`，进程中断可标`interrupted`。中断/失败重试建立可核查attempt，不能直接跳published。发布后文档活动指针指向该构建；`active`不是第二套构建状态。

区域/表格解析状态：`parsed | partial | image_only | failed`。即使parsed，仍须针对所需单元格检查数值和关系；构建可包含partial区域，但必需索引产物不齐时不能静默正常发布。

`BuildResult`含`doc_id, build_id, job_id, build_status, reused, counts, quality, errors`。任务`JobRecord`另有`job_status=queued|running|succeeded|failed|interrupted`和阶段进度，API从它读取排队情况，不把排队状态当索引已可查。

`KnowledgeSnapshot`含`snapshot_id, builds[{doc_id,build_id}], index_profile_ids, opened_at, access_scope`。查询全程固定build集合，缓存也以该集合和配置为键。模型/索引版本不兼容时拒绝使用或显式降级，不能混合向量空间。

## 4. 查询与候选

`QueryRequest`：`question, doc_ids, user_image_asset_id?, source_mode, profile_id?`。`source_mode`只有`local_only|web_allowed`；联网默认关闭。doc_ids是明确选择，空列表不会自动变为全库。local_only至少有选定文档或待分析用户图；web_allowed允许无本地文档的公开资料查询。配置profile必须是服务允许的名称，不能任意注入远程地址。

`QueryContext`：`query_id, snapshot, user_assets, budget, deadline, trace_ref`。查询附图作为本次资产读取，不自动进入长期文档库。

`QueryPlan`：`subquestions, operation?, selectors, requirements, ambiguity, web_need`。每个requirement包含`requirement_id, description, kind, selectors, required`；kind包括text_fact、table_cell、image、web。规划不确定时保留歧义，不把模型猜测的字段当已证实事实。

`RetrievalResult`：`candidates, stage_trace, route_status`。每个`Candidate`含`evidence_id, source_refs, representation, retrieval_text, asset_ids, table_ref?, route_hits[{route,rank,score,space_id?}], fused_rank, text_rerank_score?, group_refs`。视觉/文本分数只在其适用空间解释，不能把不同分数当同一概率。

`SourceRef`：`source_kind=document|user_image|web|calculation`，配相应身份。文档引用含doc/build/page、bbox及可选table/cell；网页引用含web_id、URL、标题、日期及具体片段；计算引用连接计算和原操作数。source_ref必须可沿用到最终展示，不能只有一段失去出处的文本。

## 5. 工具结果

`ToolResult`共同外壳为`tool_name, status=ok|partial|failed, evidence, missing, conflicts, errors, usage`。无结果与超时分别记录。

`CalculationEvidence`：`calculation_id, operation, value, unit, operands[{raw,normalized,unit,source_refs}], formula, constraints_checked`。输入选择失败时不提供伪造value。公式对应受支持操作，可程序重放。

`WebEvidence`：`web_id, url, title, published_at?, fetched_at, content_kind=snippet|fulltext, text, content_hash, snapshot_asset_id?, extraction_status, query_ref`。无正文时可以保留搜索摘要，但必须标snippet。按本次查询保存有限回放材料，不默认加入文档索引。

## 6. 最终材料、判定与回答

`EvidenceBundle`：`bundle_id, revision, items, groups, input_manifest, budget_report`。每个item包含`evidence_id, content, image_asset_ids, source_refs, role, provenance`；角色区分原始资料、用户图、派生计算和辅助描述。input_manifest明确实际可见文本与图片及处理配置。改变材料就递增revision并重新判定。

`EvidenceDecision`：`bundle_id, bundle_revision, answer_status, supported_requirements, missing, conflicts, uncertainties, supplement_hint`。answer_status为`sufficient|partial|insufficient|conflict|uncertain`；规则已确定的缺项/冲突不能被模型覆盖。

`AnswerResponse`：`query_id, execution_status=ok|degraded, answer_status, answer, claims, references, missing, conflicts, technical_warnings`。每个claim含`claim_id,text,evidence_ids,calculation_id?`。references只列实际使用的可访问来源。回答必须对应本次bundle和decision，不允许引用未提供的候选。

完全技术失败使用`ErrorResponse={query_id?, execution_status:failed, error:{code,message,retryable}}`，不伪装为insufficient。若部分证据可用则可返回AnswerResponse并标degraded/具体警告。响应不公开密钥、内部路径和模型隐藏推理。

## 7. 调用预算与错误

首版默认：每问模型请求最多4次；定向补取最多1轮；网页搜索最多2条查询、正文最多3页。预算是初始配置，不代表质量最优。模型规划/评估/生成/修复及网络重试都计入同一query ledger。适配器不藏额外自动重试；OCR/建库描述另有任务预算。

错误统一含`code, component, message, retryable, source_refs?`。代码至少覆盖INVALID_REQUEST、SOURCE_NOT_FOUND、BUILD_NOT_READY、PARSE_FAILED、INDEX_INCOMPATIBLE、DEPENDENCY_UNAVAILABLE、MODEL_TIMEOUT、RATE_LIMITED、CONTEXT_TOO_LARGE、TOOL_INPUT_MISSING、UNIT_MISMATCH、CONFLICTING_VALUES、DIVISION_BY_ZERO、WEB_UNAVAILABLE。业务缺项和工具错误可进入有限回答，不一律变成服务器异常。

## 8. 演进规则

契约带schema_version；已有持久化字段改变语义需迁移或新建构建。新增可选字段应有缺省行为。每次跨模块修改同时更新本文件与相关模块规格，并用一条建库/查询契约样例验证交接；无需为装饰性字段写重复测试。
