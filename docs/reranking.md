# 文本重排与视觉候选分配

初召回后的入口为`CandidateRanker(reranker).rank(question, result)`，输出RankedRetrievalResult。文本评分由TextReranker端口提供，当前适配为BgeTextReranker；视觉候选独立保留，不与文字logit混加。

## 文本路径

按融合顺序选取最多20个非空真实retrieval_text，完整保留已经包含的标题/表头/单位，问题与段落联合输入交叉编码器。模型默认BAAI/bge-reranker-v2-m3，固定revision为953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e，CPU/FP32、batch_size=2、完整句对预算1024。依据见[官方模型卡](https://huggingface.co/BAAI/bge-reranker-v2-m3)。

适配器用实际tokenizer计算包含特殊token的完整句对长度，超过预算的条目返回score=None和pair_too_long，不截掉问题或段落。只有可容纳句对才加载权重并推理；空输入不调用模型。逐批使用attention_mask及padding，输出每对一个原始logit，不使用sigmoid冒充正确概率。模型身份包含固定revision、tokenizer摘要、库版本、计算精度及长度策略。

已评分文字按logit降序，平分用RRF/身份稳定排序。超过20预算的文字保留rerank_budget原因，超长文字保留pair_too_long原因，均连同初始候选留在交付中，供后续证据准备选择、缩小有据摘录或按预算处理。未评分候选不伪造为低分，也不与已评分结果混排。默认不因重排分数负值删除材料。

## 视觉路径

CLIP初召回在所选构建内分两池搜索：区域图包括image/table_image/region_image，整页图为page_image。种类过滤在各池TopK之前执行。每池最多取CLIP总预算10个用于池间分配；默认区域图保留8、页图保留2，缺额允许另一池回填，总交付最多10。比例是可调起点，不代表已测最优值。修改clip_top_k时需同时提供总和一致的两池预算。

两池候选使用同一CLIP查询向量，仅同一空间的原始相似度用于池间合并排序。RouteMatch保留pool和原池内pool_rank及原始分数；配额分配后的单个CLIP名单生成RRF有效名次，一次渠道贡献，不按区域图/页图重复计CLIP权重。

CandidateRanker对视觉块独立交付，优先沿CLIP有效名次，其后保留融合顺序及明确图像资源。图像附带真实文字时可同时参与文本重排与视觉选择；纯图片不提交文本重排。文字分数与图像分数不相加，不让纯图因为空文字而消失。

## 数据流与验证范围

```mermaid
flowchart TD
    A[三路初召回与RRF] --> T[可读文本：最多20]
    T --> P[完整问题/段落对计数]
    P --> S[预算内：交叉编码评分]
    P --> U[超限：保留未评分原因]
    A --> V[区域图 / 整页图独立视觉候选]
    S --> R[RankedRetrievalResult]
    U --> R
    V --> R
    R --> N[有界关联取证与最终上下文准备]
```

RankedRetrievalResult包含initial、text、unscored_text、visual、reranker_profile；初召回来源、质量及各路轨迹完整保留。实际生成输入仍由answering按需求及模型预算选择，4—8文字块/1—2图是通常目标，不是本阶段硬截断。

排序结果已沿[关联取证](evidence-expansion.md)、[最终证据](evidence-bundle.md)进入[查询与回答](query-workflow.md)，用户查询图由该统一流程处理。

验证区分接口与效果：实际SQLite中的页图淹没用例验证预TopK过滤及8/2位置；真实固定tokenizer加小型未训练分类器验证句对长度、顺序、padding及logit接口。完整预训练模型的相关性质量/延迟需另行实测；后续流程已接入不改变这些验证的证据边界。
