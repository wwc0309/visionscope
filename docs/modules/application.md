# application：建库与查询编排

已接入同步IngestWorkflow.run、QueryWorkflow.run、QueryControl及SourceService，依赖[公共契约](../contracts.md)，下接业务能力，上接API/CLI。它安排谁在什么时候工作，不把OCR、融合或算术算法搬进流程类。查询见[查询与回答](../query-workflow.md)，文件建库及持久任务见[离线验证](../offline-validation.md)；后台工作器按访问阶段需求另行接入。

## 功能与效果

| 功能 | 定义 | 预期效果 |
|---|---|---|
| 建库用例 | 从接收源文件到调用准备、索引和发布，维护任务状态 | 用户能知道排队/失败/已可查，旧版本在失败时可用 |
| 查询用例 | 固定范围，规划、取证、工具、组装、判定、回答 | 不同问题共用一致出口，表格/联网不会绕过引用检查 |
| 有界补取 | 根据明确缺项安排最多一轮定向检索/搜索 | 补齐可找证据并控制延迟，避免无限代理循环 |
| 调用治理 | 截止时间、模型/搜索额度、取消与受限并发 | 同一请求的隐藏重试可见，失败能归因 |
| 来源与记录 | 组织来源读取用例和QueryTrace；保存快照/配置/阶段结果 | 答案能定位，也能重放和评测 |

## 建库流程

1. API完成基础格式校验后，提交`IngestRequest`：暂存文件引用、显示名、可选目标doc_id、允许的profile和幂等键。
2. knowledge.begin_build保存文件并返回SourceFile/BuildContext。若可复用已发布构建，直接返回reused结果，不重跑模型。
3. 更新任务parsing，调用ingestion.prepare；捕获页/区域质量，完全不可用与部分可用分开。
4. 更新任务indexing，调用knowledge.index_and_publish，后者负责存储校验及原子发布；application不能先告诉前端成功。
5. 返回BuildResult。失败记录阶段/原因，构建failed或interrupted，清理只针对本attempt临时资源，保留必要诊断。

任务采用持久记录与首版一个受限工作器。同步耗时任务不直接运行在HTTP事件循环里。进程重启发现running任务时标interrupted，重试行为可追踪。

## 查询流程

`QueryRequest → QueryContext → QueryPlan → RetrievalResult → ToolResult[] → EvidenceBundle → EvidenceDecision → AnswerResponse`。

1. 校验文档访问范围，knowledge.open_snapshot固定build集合；无文档但有用户图/允许联网时按相应来源流程处理。
2. 调用answering.plan得到所问事项、操作与必要证据。确定语法/规则可解释时无需模型规划；歧义不强行消除。
3. 有本地范围时调用retrieval；用户图按检索/证据角色保留。有外部/最新信息需求且web_allowed时可以首次搜索，全部计入搜索预算。
4. 表格工具仅在计划和候选包含可校验输入时调用；从同snapshot取得必要表格，不取“最新”表混入。网页返回也作为ToolResult。
5. answering.prepare在预算内形成实际材料；assess判定。输出缺项可定向找到且补取尚未用时，执行一轮本地补检索或允许的联网补取，合并结果后重做受影响工具、材料和判定。
6. respond统一完成格式化/生成与引用检查；简单查数、图像和网页都从这里返回。失去必要证据时不能沿用旧decision。

一次补取是业务回路上限，首次必要搜索不等于无限补取。规划/评估/生成/修复共用模型预算，传输重试消耗同一ledger；适配器不得自行叠加未记录的重试。若已用尽预算，保留可答内容并明确不足或技术原因。

## 接口与依赖

拟定`IngestWorkflow.submit/status`、`QueryWorkflow.run`、`SourceService.resolve`。输入/输出均为公共对象；组件通过构造参数装配，可在评测中注入固定候选或故障适配器。application可调用多个业务组件，组件不反向导入application。

QueryTrace至少记录query_id、快照/模型/配置、来源模式、每阶段候选与淘汰原因、工具输入输出、bundle版本、判定/补取、最终主张引用、用量与耗时。隐藏推理、密钥、整份个人文件默认不写入公开日志。运行记录与公开报告分开。

## 失败与验收

文档不存在/无访问范围返回来源错误；新构建未就绪不混读staging。模型超时但规则可核验的查值结果仍可格式化返回；没有可用结果时返回ErrorResponse，不能宣称文档无答案。取消查询后不发起新外部请求；在途调用是否停止取决于适配器并记录。

验收：A/B上传后范围正确；构建失败不替换旧版；跨表缺一个格只补一轮；local_only无搜索；图文问题最终材料含必要用户图；重复超时不超预算；模型/工具任一路技术失败不被误标为证据不存在。

职责摘要：本模块设计建库与查询用例，将文档快照、检索、工具和证据回答串成有界流程，并统一管理任务状态、调用预算和可追踪执行记录。
