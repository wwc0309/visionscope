# domain：公共对象与接口

[字段与状态的唯一入口](../contracts.md)。本模块让不同阶段对“文档、证据、计算、回答”的含义一致，避免每个模块自行拼字典。

## 功能与效果

querying.py定义QueryRequest/QueryLimits/QueryTrace、ModelReply与SemanticAssessment；responses.py定义AnswerClaim/AnswerReference/AnswerResponse/ErrorResponse/QueryResult。来源类型补充WebSourceRef和UserImageSourceRef，实际语义评估与规则判定沿同一材料身份合并，不允许模型修改工具值。

context.py提供EvidenceBudget、EvidenceGroup、EvidenceImage、OperationSupport、EvidenceOmission、EvidenceBundle和EvidenceDecision。最终输入、逐操作支持与规则判定共同绑定材料版本，见[最终证据](../evidence-bundle.md)。

indexes.py提供IndexReceipt和IndexHit，分别表示索引草稿保存凭据与单路搜索身份/分数；BuildIndexStore端口通过PreparedDocument与EncodedDocument交接保存，并提供指定构建的恢复/单路搜索。候选不复制原始事实或直接生成回答。

embeddings.py定义EncodingSpace、EncodingBatch、ChunkEmbedding与EncodedDocument，ports.py提供TextEncoder与VisionEncoder协议。文本计数和实际编码共享tokenizer身份，CLIP文字/图像空间共同保存模型及预处理版本；向量索引不以相同维数推断兼容。

文档与结构草稿对象位于documents.py；规范TableRecord/CellRecord位于tables.py，集中表头、单位、原生/OCR及数值状态。evidence.py的DocumentSourceRef统一定位文档证据。TextSelection由区域与单元格核对共用，避免两套选择规则漂移。具体字段以公共契约和实现为准。

TableGrid统一原生与视觉结构后端，NativeTableGrid保留为兼容类型名。视觉结果保存raw_html、structure_score及结构来源，不将结构标签中的生成文字当成实际格值；规范TableRecord延续这些材料用于复核。

TableSchemaProposal及TableSchemaEvidence保存表头、行标签、列单位的候选与格级依据。候选状态独立于表格解析状态，不把规则候选当成调用方已经确认的配置，也不覆盖原表格材料。

TableRecord新增warnings、completeness、schema_status和schema_evidence，分别记录提示、集合完整性和配置采用依据。CellRecord.issues限定问题影响范围；核对阶段role为unassigned，配置后再分header/row_key/data。EvidenceChunk是编码前的检索表示，保留完整计数与tokenizer_profile，表格row_range为左闭右开；原规范表格仍独立保存。

| 功能 | 定义 | 预期效果 |
|---|---|---|
| 规范对象 | 定义文档/表格/快照/候选/工具/材料/响应等轻量结构 | 下游直接消费上游输出，无须猜字段含义 |
| 状态与错误 | 分开表示构建、区域质量、证据判定和技术失败 | OCR失败不被说成原文无答案，空值不变0 |
| 接口端口 | 只为需要替换的模型、OCR、仓储、索引、资源与搜索能力定义协议 | 业务不依赖SDK和数据库实现 |
| 基础验证 | 检查ID关联、框范围、必需字段、枚举及可序列化性 | 边界错误尽早发现并带可理解原因 |

## 工作流程与输入输出

本模块无独立用户流程。入口或适配器接到外部数据后构造规范对象，执行基本验证，再交给业务模块。对象进入持久化/trace/API时转成稳定可序列化形式；资源实际读取和模型推理由其他模块执行。

输入是构造字段或外部结构映射，输出为契约对象或明确验证错误。它不接收原始PDF进行识别，也不决定检索排名、语义充分性、网络调用和文档发布。

拟定类型分组：documents/tables、evidence/query、responses/status、ports。首版可以合并少量文件，字段归属不变。协议关注方法含义，例如OCR返回规范页区域、TextEncoder返回带空间身份的向量、Generator返回内容和用量、Repository按build读写；不照抄所有第三方方法。

## 依赖与约束

尽量只依赖标准库和已选的轻量数据验证库。不得导入application、具体模型、FastAPI、SQLite游标等。Domain中保存配置身份与结构，不做全局Settings实例初始化或模型下载。

坐标统一、页码基准、Decimal序列化、缺失值和来源字段按公共契约。类型正确不等于事实正确，格式校验不充当语义核验。

## 验收与摘要

必要验收：一份PreparedDocument可被知识库消费；候选和工具结果可共同进入EvidenceBundle；0与None、文档与网页来源在往返后不混淆；错构建引用及非法框能报告原因。真实SDK对象不会穿过公共接口。

职责摘要：本模块设计统一的文档、表格、证据和回答契约，分离业务状态与技术错误，为解析、检索、工具和生成提供一致的交接结构。

表格区域交付以TablePreparationResult组织规范表、行组/视觉块、转录、结构候选和阶段问题。TableChunkingResult明确返回超限范围；TableSchemaConfig按grid_id应用。TableContinuationCandidate只记录续表关系建议，不取代已确认关系或计算依据。

正文TextChunkingResult保留分块状态与未编码字符范围，ProsePreparationResult组织单页各正文结果及同源重复关系。EvidenceChunk.text_range只表示选定原文字串位置，不能解释为PDF词级坐标；标题上下文与来源范围分别保存。

prepared.py定义PreparedDocument、PreparationIssue与RegionAssociation，集中完整准备材料和来源关系。主体区域primary_region_id与附加标题/图注引用分开，字符范围仍定位选定原文；执行degraded不等于原文无答案或已发布索引。

PreparedReceipt表达草稿保存数量、格式版本及复用结果；PreparedStore端口定义按build保存/恢复与块、表定向读取。validation.py提供无I/O的PreparedDocument结构校验，准备与存储恢复共用，资源存在性由端口持有方检查。
