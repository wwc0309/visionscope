# 三路初召回与加权RRF

`HybridRetriever(reader, text, vision, profile=...).retrieve(question, snapshot, access_scope=...)`接收完整文字问题及已登记发布快照，返回带原块来源的融合候选。配置和交付对象位于domain/retrieval.py，协调实现位于retrieval/hybrid.py。

查询附图由可信应用验证会话后，以query_image_asset_id传入；CLIP路线改用图像编码，文字路线仍处理原问题。KeywordRetriever提供明确BM25降级，不伪造缺失的向量或重排分数，故障在查询轨迹和响应中保留。接线见[查询与回答](./query-workflow.md)。

```mermaid
flowchart TD
    Q[完整文字问题与固定快照] --> V[验证快照及当前访问范围]
    V --> K[BM25：最多15]
    V --> B[BGE查询编码：文字库最多20]
    V --> C[CLIP文字编码：图像库最多10]
    K --> F[路内去重与加权RRF]
    B --> F
    C --> F
    F --> S[同快照批量读取原块与图像引用]
    S --> R[RetrievalResult：候选与各路轨迹]
    R --> N[后续文本重排 / 视觉配额 / 关联补取]
```

## 查询与范围

视觉初召回现已在TopK之前按区域图/页图过滤并分池，默认8/2且缺额回填。配额后名单只作为一条CLIP路线参与RRF，保留池内原始名次；后续已接CandidateRanker及完整句对重排，见[重排与视觉分配](./reranking.md)。

验证快照后再调用模型。空本地快照返回空候选，各路标记skipped，不下载或调用编码模型。正常无匹配标记empty，技术异常直接向上交应用层处理，避免将故障当作文档没有相关资料。

BGE文字查询使用与库内文字一致的TextEncoder；CLIP文字查询通过VisionEncoder进入对应图像空间，库内搜索modality=image。两份查询表示分别生成，不跨空间比较，不将BGE向量用于CLIP截图库。适配器负责完整长度检查，不静默截断问题。当前接口处理文字问题；用户附图及多查询表示的路内合并沿后续查询编排接入。

## 初始配置

RetrievalProfile默认BM25/BGE/CLIP上限15/20/10，RRF常数60、权重0.3/0.4/0.3。数量与权重均显式验证并随结果保留。各路可少于上限，不凑满无关候选。当前三路顺序调用并复用注入的编码器实例；不宣称并发模型推理。

## 融合规则

`weighted_rrf(rankings, profile)`按(build_id, chunk_id)识别证据，单路重复仅计首次命中并压实有效名次。跨路同一证据合并为一个候选，不同来源的相同文字分别保留。

每次有效命中的贡献是`weight/(60+rank)`，rank从1开始，跨路贡献相加。例如BM25第一名、BGE第三名的同一块得分为`0.3/61 + 0.4/63`。原始BM25/余弦分数只记录在RouteMatch中，不参加该加法；对原分数作保持排名的缩放不改变融合排序。RRF思想见[Elasticsearch说明](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/reciprocal-rank-fusion)。

融合相同时按build/chunk身份稳定排序，不做固定全局Top5截断。RouteMatch保留route、rank、raw_score、contribution和空间/实际命中图片身份。RouteTrace保留各路请求数、实际/去重数量、空间、耗时及状态；耗时包含该路线实际执行的查询编码与搜索。

## 来源交付

融合后按build批量取得同快照EvidenceChunk，检查顺序、所属文档/构建和命中图像实际属于块。RetrievalCandidate保留原块、rrf_score和全部匹配轨迹，因此后续可以读取表格父关系、原图、来源位置及质量，不需要从纯字符串猜来源。

纯视觉无文字候选保留资产。融合结果是较宽的候选集合，文本重排最多20的预算、CLIP区域图/页图子池、关联扩展及最终上下文选择由后续步骤接入；当前初召回不提前丢弃这些候选或声称完成重排。

验收分别检查算法和模型效果：可控排名验证精确贡献、重复抑制、不同来源保留及原分数尺度不变性；真实SQLite快照/分词/搜索配合明确向量夹具验证调用与来源闭合。完整预训练模型召回质量和端到端效果使用独立实测数据。
