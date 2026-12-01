# 查询编排与统一回答

`QueryWorkflow.run`将固定快照、检索、工具、实际材料、证据判定和回答接为一个有界流程。文字、表格、图像与网页均经过同一证据和引用出口，工具不自行返回最终答案。

```mermaid
flowchart TD
    A[QueryRequest + 当前权限 / 会话] --> B[固定KnowledgeSnapshot]
    B --> C[规则优先 / 按需模型规划]
    C --> D[混合检索 / 附图CLIP检索]
    D --> E[重排与同表关联取证]
    E --> F[同快照表格查值与白名单计算]
    W[显式允许的公开搜索与正文] --> G[实际证据准备与完整输入预算]
    I[会话登记的必要附图] --> G
    F --> G
    G --> H[规则优先 / 按需语义充分性评估]
    H -->|明确缺项且尚有额度| S[最多一轮定向补取]
    S --> E
    S --> W
    H --> R[确定性格式化 / 模型生成]
    R --> V[来源归属与主张支持检查]
    V --> Z[AnswerResponse + 实际引用]
```

## 入口与装配

离线文件入口现由IngestWorkflow与CLI接入，生成侧可选择进程内LocalQwenJsonModel或HTTP服务；小模型检查及完整文件用例见[离线指南](./offline-validation.md)。生成设备与CPU解析/检索设备分别配置。API/UI不作为建库问答验证的前置条件。

`bootstrap.build_runtime(RuntimeConfig)`装配真实SQLite材料/索引/发布、资源存储、BGE/CLIP/重排、页面准备、OCR/表格、图文模型HTTP和可选搜索。模型按各适配器首次使用加载；生成可以接兼容Chat Completions的自托管开源服务。[vLLM兼容服务说明](https://docs.vllm.ai/en/latest/serving/openai_compatible_server/)

生成服务配置与计数processor需对应相同模型、固定版本和图像处理规则。`ProcessorInputCounter`采用processor聊天模板的完整input_ids，不用BGE长度估计生成上下文；具体任务发送前再次计入任务指令、候选主张和实际图片。[Transformers多模态聊天模板](https://huggingface.co/docs/transformers/v4.57.0/chat_templating_multimodal)

模型及搜索凭据从服务环境读取，变量见根目录`.env.example`；程序不自动读取仓库中的秘密文件。完整权重和运行材料位于忽略的var，API/UI入口复用该Runtime，不另写查询算法。

```python
from pathlib import Path
from visionscope.bootstrap import RuntimeConfig, build_runtime
from visionscope.domain.querying import QueryRequest

runtime = build_runtime(RuntimeConfig.from_env(Path.cwd()))
request = QueryRequest(question="Beta比Alpha重多少克？", doc_ids=selected_doc_ids)
result = runtime.query.run(request, access_scope=allowed_doc_ids, owner_ref=session_id)
response = result.response
```

selected_doc_ids是本次选择，allowed_doc_ids来自可信入口授权；两者不能相互替代。空本地列表不扩展到全库；本地模式须提供文档或附图，允许联网时可进行纯网页查询。

## 规划、取证与工具

1. 入口验证问题、范围、来源模式、附图会话与并发额度，固定已发布构建。
2. QueryPlanner优先使用明确规则。规则外可请求模型输出受限QueryPlan，校验原问题字符位置、字段、状态和操作白名单；模型不能改变问题或打开联网。需澄清的问题保持澄清状态。
3. HybridRetriever执行BM25/BGE/CLIP及加权RRF。附图已获准时，CLIP路线用图像编码，BGE/BM25仍使用文字。CandidateRanker与EvidenceExpander保留各自真实交付和未评分原因。
4. 工具只从候选表引用及同快照规范表读数。跨表操作在各需求唯一选格后形成显式绑定，再执行既有字段/口径/单位检查；歧义来源不按上传顺序自动选定。
5. EvidencePreparer核对原块与原图、重放工具，组装预算内完整材料；必要附图先保留。语义评估和生成只读这份实际材料。

编码/重排模型不可用时，可明确降级为真实BM25和未评分原候选；轨迹记录故障与skipped路线，不伪造向量或重排分数。数据身份/结构不一致不通过这种降级绕过验证。

## 证据判断与回答

确定性工具支持走EvidencePolicy。SemanticAssessor只评估开放问题，或没有规范表工具证据的查值；它返回允许目标的状态、实际证据ID及逐字片段，图片引用不捏造OCR文字。原文片段、ID、材料身份和版本均须核对。

模型不能把未核实格、单位不兼容、计算输入不足或冲突改成计算成功。显式允许联网时，本地没有该对象的lookup可引用独立网页事实，并明确网页来源；这不会填补原表格或成为未经核对的跨表算术操作数。

AnswerComposer统一返回：

- 确定性结果按实际工具值/单位格式化，保留计算与原格引用。
- 语义结论先生成受限claims，再单独核对每项是否被其引用材料支持。
- 引用越界、输出格式错误或核对未通过时，移除相关结论；可回退评估中已核对的逐字摘录，不以模型自由数值填空。
- 额度不足时不再发模型请求，保留已核实的计算/摘录；图像结论无可靠支持时保持不确定。
- 原文/工具冲突展示双方出处，不任意选择一个数值。回答覆盖减少后，answer_status与missing同步调整。

引用合法性和语义正确性分别检查。语义评估与核对可以复用同基座，但错误可能相关，后续分层评测独立检查支持率与错误拒答；结构化JSON通过不代表模型事实效果通过。

## 一轮补取与共享预算

默认每问最多4次模型、2次搜索、3次正文HTTP请求、1轮业务补取、120秒总时限、2问并发。参数由可信服务配置控制。

QueryControl在发请求前记账，失败不返还额度；规划、评估、生成和核对共用模型次数。HTTP适配器不自动重试或跟随带凭据的服务端重定向。正文每个重定向跳转计一次fetch，防止通过跳转绕过次数上限。供应商报告的token用量单独累积，不等同于调用次数。

初次判定存在可定位缺项时，按缺失需求构造本地定向词；或在已允许联网时发送尚未搜索的公开词。补取合并旧候选和新增候选，不重复累计多轮RRF，重新执行必要工具、材料和判定。相同材料版本复用既有判定，避免无变化重复评估。

已知来源冲突、预算裁掉的证据或未核实单元格不会触发盲目追加资料来挑选数值。取消/超时在组件边界阻止后续调用；本地库内部在途推理的实际终止能力取决于该适配器。

## 联网来源

WebSearchTool只在web_allowed下工作。外发词来自明确public_queries或有界原问题，不从整份私有文件抽取长段文字；“只根据文件”等限制进一步关闭联网。首次外部/最新信息搜索和之后补取共用额度。

Tavily采用basic搜索、最多Top3，不请求供应商生成答案或自动参数。返回搜索摘要后，由PublicPageFetcher逐跳核验公开地址、全部DNS地址、端口和最终目标；固定已验证IP连接，TLS仍验证原主机。阻止本地/内网、凭据URL和DNS重绑定，限制时长、大小、类型及重定向。凭据端点不跟随重定向。[Tavily搜索接口](https://docs.tavily.com/documentation/api-reference/endpoint/search)

抽取正文则标fulltext，失败可保留snippet及原因，不能把摘要写成阅读全文。fetched_at与published_at分开；未知发布日期保留空。网页文本/哈希/来源按本次查询保存，不修改长期PDF索引或固定文档快照。

## 两种图片入口

图片入库：ImagePagePreparer验证单帧PNG/JPEG、处理EXIF方向、透明底合成白色并保存规范RGB PNG，形成空原生文字层单页。SourcePagePreparer将PDF与图片交给同一个DocumentPreparer，继续版面/OCR/规范表/文字和视觉分块。原生PDF表线仅在PDF来源使用。

查询附图：QueryImageStore登记短期图像及会话，读取时校验owner_ref与有效期。它可以用于CLIP以图搜图，同时作为必要图送入实际材料；不自动进入长期文档索引。SourceService解析文档/网页/附图引用，读取文档仍检查固定快照与当前权限，附图仍检查会话。本地Path仅供可信API流式响应，不写进公开答案。

## 响应、记录与验证

AnswerResponse包含execution_status、answer_status、claims、实际references、missing/conflicts和技术警告。无资料是业务结果；模型/搜索故障导致无法形成可靠结论时使用ErrorResponse，不冒称原文没有答案。局部故障而计算或摘录仍可靠时保留有限回答并标degraded。

QueryResult将响应和内部QueryTrace分开。轨迹记录固定构建、实际材料版本、各阶段状态、次数、模型报告用量、公开搜索词及补取词。QueryArtifactStore原子保存快照、计划、bundle、判定、响应与轨迹到私有var/queries，供回放和评测；不写入公开仓库。

组合验证覆盖真实SQLite/BM25/规范表到500g答案、跨表唯一绑定、部分缺证、冲突、一次补取后的材料更新、调用额度/取消/权限、引用错误与摘录回退、网页和会话附图。HTTP格式和模型语义通过明确夹具分别检查，真实服务效果由相应配置的独立实测报告给出。
