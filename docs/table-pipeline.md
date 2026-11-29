# 表格建库流程

表格在建库阶段形成结构化底稿、文字检索块和独立视觉入口。查询工具读取规范表格执行查值与计算，视觉模型可通过原截图复核内容；两者共享来源。

## 调用入口与数据流

`ingestion.tables.prepare_table_region`接收同一构建的SourceFile、PageRecord和已裁图table区域，通过端口调用原生读取、视觉结构和区域OCR，返回TablePreparationResult。本函数不发布索引，也不执行问答或计算。

```mermaid
flowchart TD
    A[已准备的页面与表格区域截图] --> B[选择结构来源]
    B --> C[可靠原生网格]
    B --> D[截图结构恢复]
    B --> E[无网格：保留 image_only]
    C --> F[复用转录或按需 OCR 一次]
    D --> F
    E --> F
    F --> G[格内核对与配置规范化]
    G --> H[预算内表格行组块]
    G --> I[每表一个截图视觉块]
    H --> J[TablePreparationResult]
    I --> J
    J --> K[文档组装与后续知识构建]
```

## 结构选择规则

| 条件 | 处理 |
|---|---|
| 原生候选完整 | 优先保留原生结构与格值 |
| 没有原生候选 | 尝试区域截图结构模型 |
| 单个原生候选不完整 | 尝试视觉结构；视觉完整时替换，否则保留原生局部材料 |
| 原生返回多个候选 | 全部保留；不能用区域级单个视觉结果覆盖多张表 |
| 所有结构入口无结果 | 创建行列为0的image_only记录，保留截图及转录 |
| 结构后端技术失败 | 记录阶段error及degraded状态，继续可用路径 |

原生及视觉候选保留在candidate_grids供复查；选定路径记录selected_backend。多表共用区域图时，各视觉块标shared_region_image，后续视觉输入按asset_id复用图片。

## OCR与配置

- 已有同区域RegionTranscription时直接复用。
- 视觉结构、缺失文字或异常文字需要OCR时，最多识别一次整个区域。
- 原生各格均有通过字符质量检查的文字时优先保留，不为每格重复识别。
- 一个区域包含多个原生表时，按格框分别关联同一份区域OCR；不把其他表的文字标成当前表的事实。

显式配置使用`table_configs[grid_id] = TableSchemaConfig(...)`，包含表头行数、行标签列、单位、表名及口径说明。键须对应选定网格，结构替换后不能把旧格位置配置直接套到新网格。配置格式在推理前检查，范围在结构选定后检查；无效配置明确抛错。

格内核对只执行一次。无明确表头配置时，仅采用无歧义规则候选并记heuristic及格级依据；识别不确定的格、缺失关系及单位冲突继续保留状态。标题和表外说明由有来源依据的调用配置提供，不能通过上传文件名推断单位或计算口径。

## 文字与视觉检索表示

`prepare_table_chunks`按不可拆行组生成预算内table_rows块，返回超限skipped_ranges。超限组前后的可用行组继续保留，不跨过缺口拼成一个连续范围；严格调用方可使用chunk_table_rows要求全部行组均可编码。

每块重复表头、单位和口径，跨行合并格单份；完整文本计数包含这些前缀与特殊token。计数器和tokenizer_profile由实际编码适配器提供。

`chunk_table_image`为每表生成table_image块，保留原截图。附带文字来自真实表名、表头、单位、口径、原区域转录或已有原生区域文字；未核对候选有明确标记。文字片段超预算仅从检索表示中省略并标image_text_budget_limited，原TableRecord/RegionTranscription不变。没有真实文字时retrieval_text为空、token_count为0，消费者只执行图像编码，不生成占位“图片描述”。

无网格、结构无法规范化或行组超限都不删除截图。多表区域的共享OCR不拼入某一张表的视觉文字入口，避免跨表误归属。

## 状态与消费约定

| 字段 | 表示什么 |
|---|---|
| TableRecord.parse_status | parsed、partial或image_only，表示表格解析情况 |
| TableRecord.schema_status | explicit、heuristic或unresolved，表示配置采用方式 |
| TableRecord.completeness | complete或uncertain，表示集合完整性 |
| TablePreparationResult.execution_status | succeeded或degraded，区分有效处理与技术降级 |
| TablePreparationResult.issues | 问题码、阶段、严重程度、网格及简短诊断 |
| TablePreparationResult.skipped_ranges | 哪些原子行组没有进入文字编码 |

底层错误不会伪装成“原文没有表格”。返回诊断不暴露内部路径；调试日志可追踪异常链。未知编程错误和计数器错误不作为普通超限吞掉。

文档组装应保留tables、chunks、transcription、候选及区域错误；之后知识构建再持久化与索引。文字编码跳过空文本，图像编码按asset_id复用；查询计算继续读取原TableRecord，并核对格值、配置及集合完整性。

## 跨页续表候选

`suggest_table_continuations`在文档级材料齐备后调用。要求同一文档构建、相邻页面、明确续表/continued标题线索，以及标题主体、表头、列单位、行键列和口径说明一致。

返回TableContinuationCandidate及理由，不拼接单元格或写入已确认关系。多个前表同时满足条件时全部标ambiguous；同模板或邻页本身不足以确认续表。后续跨表计算还须核对实际操作数与口径。
