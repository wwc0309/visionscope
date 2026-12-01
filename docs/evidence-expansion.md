# 有界表格关联取证

`EvidenceExpander(reader, profile=...).expand(ranked, snapshot, access_scope=..., anchors=None)`在排序后读取结构关联材料，输出ExpandedRetrievalResult。扩展只读取已有规范材料，不调用模型、不重新解析文件，也不修改原排名或为新增材料制造分数。

## 锚点与预算

锚点是明确的(build_id, chunk_id)。调用方可从原召回候选显式指定；省略时按已评分文字、视觉、未评分文字的顺序选择table_rows，去重后默认最多3个。所有锚点来自原始候选，新增材料不再作为锚点递归扩展。

默认最多新增6个唯一块，可配置为0。已有初召回候选只记录关联，不占新增预算；同一新增块被多个锚点引用只存一次，保留多条关联来源。预算用尽返回added_chunk_budget原因，不声称所需资料已齐全。

## 关联读取

SnapshotReader.related_table_chunks先核对登记快照及当前权限，再恢复该build的规范材料，确认传入锚点与持久原块完全一致。

对于table_rows锚点：

1. 核对parent_table_id及同行组范围，范围使用全表0基左闭右开行号，包含表头占用行的偏移。
2. 仅在同一父表内找end等于锚点start的前组，以及start等于锚点end的后组；每个方向最多取一个唯一结果。
3. 多个同方向邻组标记歧义，不任选其中之一。缺失行组不会跳过间隙去拿最近一块；重叠行组保留问题。
4. 同表唯一table_image可关联，实际图片资源必须属于TableRecord.crop_asset_ids。

table_image锚点缺少明确行选择器时保留table_image_requires_row_selector，不任意选第一行代表问题目标。正文/其他类型不按物理相邻位置自动扩展。当前不根据相似标题、页码或未确认续表候选推断跨页同表；后续可在需求选择器与可靠关系基础上扩展。

## 交付与下游

```mermaid
flowchart LR
    A[排序结果与固定快照] --> B[选择原始行组锚点]
    B --> C[同表前后连续行组 / 表图]
    C --> D[去重、预算、原块核对]
    D --> E[新增材料与关联轨迹]
    E --> F[问题需求与工具选择]
    F --> G[实际证据准备与充分性判断]
```

ExpandedRetrievalResult保留ranked、去重added、links、traces及配置。EvidenceLink说明锚点/目标身份、previous_row_group/next_row_group/same_table_image及already_retrieved；ExpansionTrace记录新增数量和歧义/预算原因。新增材料无RRF或rerank评分，不混入已评分文本列表。

结构关联只说明材料有可靠来源关系。比较题仍须核对两方的主体/时期/指标/单位；远距离行、另一张表或未找到字段，需要后续需求规划、受控补检索或表格工具处理。最终输入仍受回答层实际预算约束。

验收使用实际原生表按行重新分块，保留表头、单元格引用及截图，配合真实SQLite发布快照和明确排序/向量夹具检查前后邻组、截图、已有材料/共享资源去重、数量上限、歧义和旧版本稳定性。关联验证与语义充分性评估分别记录。
