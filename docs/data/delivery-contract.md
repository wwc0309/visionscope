# 冻结数据包格式

采用visionscope-case-v1，由training.data.CasePackage直接加载。公开发布包位于data/sft，只有已准入的train/dev/test案例；来源与划分见[数据说明](README.md)。

## 文件和身份

| 文件 | 内容 |
|---|---|
| sources.jsonl | source_id/family_id、作者与标题、URL、原始版本SHA-256、许可与用途依据 |
| assets.jsonl | asset_id/source_id、包内图片路径、字节大小、SHA-256、尺寸、来源页和变换链 |
| cases/train.jsonl | 1899条训练案例 |
| cases/dev.jsonl | 370条开发案例 |
| cases/test.jsonl | 363条测试案例 |
| annotations | case_id关联的必要证据组和语义标注 |
| reports | 实际分布、准入、预算及精简前后等价检查 |
| manifest.json | 冻结身份、数量、模型版本、训练就绪状态 |
| checksums.sha256 | 逐文件字节校验 |

case_id、source_id、family_id和common_question_id保持稳定。同一来源家族/问题变体不跨分区。运行时query_id/build_id/bundle_id由工程生成，离线数据不伪造这些身份。

## 案例字段

| 字段 | 定义 |
|---|---|
| model_task | generate或assess |
| question | 用户问题 |
| evidence_mode | text_only、table_text、visual_only或multimodal |
| evidence | evidence_id、kind、实际文字text、必要图片asset_ids及sources定位 |
| gold | answer_status、answer、claims、missing、conflicts、uncertainties；assess另有findings |
| evaluation_facts | 可选的主体、指标别名、数值、单位别名和引用，用于标量评分 |
| lineage | 真实/合成来源和处理变换 |
| review | 准入状态、实际检查方法、检查者类型及时间 |
| truth_sidecar | 包内核验标注相对路径，不进入模型提示 |

来源定位包含source_id、page_number、bbox_norm，以及适用的table_id/cell_id。bbox_norm为归一化xyxy。文字证据直接内联，不要求附带原始PDF。图片路径相对于包根目录，按内容哈希去重，父资产通过transform.provenance_parents追溯。

## 监督与可见性

assess预测supported/partial/missing/conflict/uncertain；partial带具体missing。文字quote逐字匹配实际证据，图片quote为空。generate目标只含带evidence_ids的claims，结论采用中文。

visual_only不混入转录或答案提示；审核侧车、原QA标签和隐藏真值不加入user消息。只有assistant目标参与损失，prompt、图片占位和padding置为-100。

## 数字与单位

明确标量使用Decimal字符串，记录主体、指标、数值和单位。空值不当作0。只有声明且同量纲的单位做显式换算。开放解释、范围和复杂公式不强制使用标量正则评分。

## 准入与冻结

本包已过滤未译完、残缺和未准入记录，全部review.status为accepted；方法记录为实际模型辅助与程序检查。结构通过、固定证据评测和完整RAG评测分别报告。

数据身份使用固定正斜线路径和真实文件SHA-256，Git文本采用LF，保持Windows/Linux一致。训练入口校验manifest中的package_hash与sft_training_ready。修改任何案例、来源或图片后需要重新验收并发布新版本。

[任务接口](training-contract.md) · [安装与运行](../release-training.md)
