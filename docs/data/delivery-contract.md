# 数据交付格式与清洗规范

版本：visionscope-case-v1 / 2026-12-01。共同适用于[小模型验证指南](./validation-data-guide.md)与[正式SFT指南](./sft-data-guide.md)。采集包由training/data.py校验并转换为固定证据输入，运行方式见[训练流程](../training-workflow.md)。结构校验不代替语义审核。

## 1. 工程、标注、训练分开

工程验证以原文件为输入，检查解析、检索、计算、实际材料和最终回答。离线SFT以已冻结的固定证据为输入，加载本地基座和LoRA进行前向/反向训练，不在每个batch重新跑RAG，不通过模型API调用来更新参数。

本轮训练目标为生成侧：问题＋可见证据＋允许回答事项→claims。拒答/冲突等完整gold仍用于工程评测，但不自动转成生成监督。先交可移植案例和gold；之后针对锁定基座做processor编码及assistant监督mask。

canonical case与运行时对象分开。case_id/family_id/source_id由采集流程稳定分配；query_id/build_id/snapshot_id/bundle_id与资产资源身份由项目程序生成，协作模型不得伪造已登记身份或训练用量。

## 2. 文件包结构

以下是交付时应实际创建的目录，本次指南编写不创建训练数据：

```text
smoke-v1/ 或 formal-v1/
  README.md
  manifest.json
  sources.jsonl
  assets.jsonl
  raw/                         # 未修改的PDF/图片/原始QA/源表/生成源文件
  derived/                     # 页图、裁图、转录与规范表；可从raw追溯
  cases/
    train.jsonl                # smoke包使用smoke_train.jsonl
    dev.jsonl                  # smoke包使用smoke_dev.jsonl
    test.jsonl                 # smoke包使用smoke_check.jsonl
    train_aux.jsonl            # 正式包辅助案例；split仍为train，非SFT监督
    external_test.jsonl        # 可选，公开基准保持原测试用途
  annotations/                 # 核验用表格、计算、人工说明，默认不入模型
  reports/
    cleaning_log.jsonl
    quarantine.jsonl
    review_log.jsonl
    split_manifest.json
    quality_report.json
    quality_report.md
  checksums.sha256
```

正式项目中的根位置为var/datasets/sft/。所有数据路径相对本数据包根，使用`/`，禁止绝对路径、`..`跳出、外部临时目录或仅在聊天里存在的图像。交付前验证每个资产路径确实存在。

原始QA或CSV可以存raw供审核；只有cases.evidence明确声明的材料可以送给模型。annotations/不是额外可见上下文。数据与权重默认不上传公开GitHub，指南与可分享格式说明可以公开。

## 3. manifest与来源

### manifest.json

至少包括：schema_version、dataset_id、purpose(smoke/sft)、created_at、collection_status(partial/complete)、case_count、eligible_generation_count、auxiliary_count、split_counts、family_counts、origin_counts、language_counts、status_counts、source_revisions、selection_seed、cleaning_rules_version、known_gaps。

这些数字从实际文件统计，不能填写目标数冒充已完成数量。案例数、阶段训练记录数和token数分开。未实际编码时token统计记null，不估计后写成实测值。

### sources.jsonl：每行一份原始资料/数据记录

| 字段 | 类型/含义 |
|---|---|
| source_id / family_id | 稳定字符串；同源版本和变体共用family |
| title / publisher / version | 实际标题、机构/作者与版本；未知字段为null |
| source_url / download_url | 可核对原始发布页与下载地址；自制资料可为null |
| retrieved_at | 真实获取时间，不能用它冒充文档发布时间 |
| original_dataset / original_config / original_split / original_record_id | 来自公开集时保留，其他可null |
| revision | 仓库提交/数据版本；未提供时记录实际下载文件哈希与获取时间，不编commit |
| raw_asset_ids | 对应assets清单的实际文件 |
| license_label / license_url / usage_basis | 数据卡、原文或用户提供的实际使用依据；未核实标unknown并待审 |
| origin | real/synthetic，描述原材料来源，不把模型辅助出题自动当原文合成 |
| training_allowed / training_usage_status | 核验后的训练准入布尔值及用途依据状态；缺失或待核查不进入训练 |
| acquisition_status | acquired/unavailable/pending；下载失败不标acquired |

区分数据集派生部分、原图/原文与代码的来源条件。不用Apache/GPL等代码标签替代全部数据来源说明。无法确定时记录缺口，不作自行授权判断。

### assets.jsonl：每行一个本地文件

必需字段：asset_id、source_id、path、media_type、sha256、size_bytes、role、parent_asset_id、page_number、transform、width、height。

role为original/page_image/crop/transcript/table/qa/source_data等；不适用字段为null。PDF页码从1开始；独立图像的逻辑单页记1并注明来源为standalone_image，不伪装原PDF页码。图像宽高必须实际读取。sha256从真实字节计算，不能由语言模型猜测。

transform记录渲染DPI、旋转/EXIF、裁图边界、缩放和生成工具版本；原件不覆盖。无法获取原PDF只交原始图片时，在来源中注明。

## 4. cases JSONL规范

UTF-8编码，每行一个完整JSON对象；无注释、尾逗号、NaN或Infinity。空值用null，数量/索引用整数，精确规范数值用字符串，禁止混用空串、0和null表示未知。

| 顶层字段 | 类型/要求 |
|---|---|
| schema_version | 固定visionscope-case-v1 |
| case_id / family_id | 包内唯一case_id；family关联sources |
| dataset_kind | smoke/sft/external_eval |
| split | smoke_train/smoke_dev/smoke_check/train/dev/test/external_test |
| origin | real/synthetic/mixed；问题或变体生成过程另在lineage说明 |
| language / domain | 如zh、en；technical/educational/business/other |
| evidence_mode | text_only/table_text/visual_only/multimodal |
| task_tags | 字符串数组，如lookup、comparison、explain、missing、conflict |
| question | 用户实际可见的问题，不夹标准答案或teacher说明 |
| evidence | 下述证据对象数组；可为空，空证据案例需有核验依据 |
| gold | 完整案例标注，见下文 |
| generation_eligible | 是否具有与现有generate接口一致、可监督的非空claims；非train也可标能力，但划分仍控制是否进入训练 |
| truth_sidecar | annotations/中审核材料的相对路径数组，默认不入模型 |
| lineage | parent_case_id、transforms、generator、prompt_version、original_case_ids；未知为null/空数组 |
| review | status(candidate/accepted/quarantine/rejected)、checks、reviewer_type、reviewer_id、checked_at、notes |

reviewer_type区分program/human/model；checks列出实际执行的项目。模型提议不能伪装人工确认；没有真实程序检查也不能写program通过。accepted须有与原材料对应的确定性或人工核验依据，model-only建议保留candidate。

### 每个evidence对象

必需字段：evidence_id、kind、text、asset_ids、sources。

- evidence_id为案例内唯一标识，如e001；同案例gold中的引用必须匹配。运行时ID可由转换器重映射，但输入/监督须同步。
- kind为text/table/image/calculation。text只包含实际可见文字；无文字图像用空串，不能填含金答案的图像描述。
- asset_ids指向assets.jsonl，图片数/顺序必须和模型消息对应。文本块可以保留原图溯源资产，是否实际输入图片由evidence_mode与材料清单明确，不隐式加载所有关联图。
- sources是来源定位数组：source_id、page_number、bbox_norm、table_id、cell_id；不适用为null。bbox_norm为显示整页[左,上,右,下]，每项0—1且框非空；未知为null，不凭想象填写精细坐标。完整页证据可用[0,0,1,1]。
- calculation仅接受可重放派生证据，原操作数、单位、公式及来源在sidecar完整保存；输入中的结果不能被称为视觉模型自行读数或自行算出。

### gold对象

必需字段：answer_status、answer、claims、missing、conflicts、uncertainties。

- answer_status为sufficient/partial/insufficient/conflict/uncertain。
- claims数组每项含claim_id、target、text、evidence_ids。target使用question或已核验的operation_N；采集时无法确定运行时操作映射，标review，后续转换器核对，不手工编QueryPlan。
- missing/uncertainties为具体字符串数组；conflicts每项含description与evidence_ids。
- sufficient：必要事项都有可见支持；partial：有可靠claims且仍有明确缺项；insufficient：当前材料缺必要信息，不生成猜测claims。
- conflict：相同比较条件下仍矛盾，保留各方来源，可展示引用原文但不选唯一值。uncertain：质量或关系不明，描述不确定原因，不冒充技术故障。
- answer为案例完整人类可读答案，便于审核与端到端评测；它不自动等于本轮SFT的assistant目标。

如下仅为格式示意，不是已收集数据。路径、资产及审核状态应由实际交付补齐：

```json
{
  "schema_version": "visionscope-case-v1",
  "case_id": "demo_001",
  "family_id": "demo_device_family",
  "dataset_kind": "sft",
  "split": "train",
  "origin": "synthetic",
  "language": "zh",
  "domain": "technical",
  "evidence_mode": "text_only",
  "task_tags": ["explain"],
  "question": "请依据材料概括Alpha设备的重量信息。",
  "evidence": [{
    "evidence_id": "e001",
    "kind": "text",
    "text": "Alpha设备的重量为1.5 kg。",
    "asset_ids": [],
    "sources": [{"source_id": "demo_source", "page_number": 1,
      "bbox_norm": null, "table_id": null, "cell_id": null}]
  }],
  "gold": {
    "answer_status": "sufficient",
    "answer": "Alpha设备重量为1.5 kg。[e001]",
    "claims": [{"claim_id": "c001", "target": "question",
      "text": "Alpha设备重量为1.5 kg。", "evidence_ids": ["e001"]}],
    "missing": [], "conflicts": [], "uncertainties": []
  },
  "generation_eligible": true,
  "truth_sidecar": [],
  "lineage": {"parent_case_id": null, "transforms": [],
    "generator": null, "prompt_version": null, "original_case_ids": []},
  "review": {"status": "candidate", "checks": [], "reviewer_type": "model",
    "reviewer_id": null, "checked_at": null,
    "notes": ["格式示意，尚未获取实际文件及核验"]}
}
```

## 5. 从统一案例到实际模型训练

采集交付保留canonical cases；训练转换器完成以下工作，不要求采集模型为不同基座分别造两套事实：

1. 读取固定问题、实际证据与图像，构造与answering/context.py一致的input文本；需要的计划与系统身份由程序生成并验证。
2. 为生成阶段构造allowed_findings，只含允许目标、原文引用/图片身份，不包含审核答案或隐藏CSV。它对应现有评估阶段的输出；使用gold支持选择时记oracle_evidence/oracle_findings，不能宣称端到端自动评估也达到同样效果。
3. 按infrastructure/chat_model.py中的generate提示构造消息，user payload为`{"input": "实际材料文本", "allowed_findings": [...]}`，附上明确可见图像。
4. assistant目标严格为`{"claims":[{"target":"question","text":"Alpha设备重量为1.5 kg。","evidence_ids":["e001"]}]}`；不训练模型输出query_id、执行状态、耗时、用量或完整references。程序最终再组织AnswerResponse。
5. partial案例只监督获支持事项的claims，missing由工程保留；insufficient/conflict/uncertain且无生成事项的案例，本轮不入生成损失，保留用于评测/未来专项任务。
6. 仅train/smoke_train中accepted且generation_eligible=true的案例可进入相应SFT；dev/test及aux文件不得因该标志为true而进入训练。
7. 锁定基座和processor后编码聊天模板，检查图像占位/文件一致、完整长度、assistant有效labels与mask。原始gold、sidecar、来源元数据不直接拼进模型上下文。

如以后确认训练assess或verify，应为其分别生成现有代码对应的findings或supported_claim_ids结构，并清楚统计各任务比例；不擅自把三种不同目标拼为一个API输出。若希望模型一次输出完整答案与拒答状态，需要先修改并确认线上接口，再修改监督格式。

## 6. 清洗流水线与建议

### 6.1 原始文件与文本

核对文件签名/实际类型、能否打开、页数与截断、图片尺寸/EXIF、缺页、黑页/全白页、旋转和低清晰度。技术坏文件进入隔离，不直接标语言模型insufficient。

文本保留raw与cleaned两份，另建comparison_norm供去重。空白、换行、Unicode兼容字符可在比较视图规范化，但不全局改写数学符号、大小写敏感型号、单位或上下标。删页眉页脚要有稳定模板依据，保留页码来源；表格脚注、章节标题、单位和限制条件不作噪声删除。

OCR原结果、置信度与原生层分别保存；缺分记null，不统一填0.9。置信分只作复核线索，不是事实正确概率。人工纠错保存具体页/框、before/after和原图依据。无法判断的字或小数点不让teacher自动补齐。

### 6.2 表格、图表与计算

保存原图、行列/合并关系、表头、行标签、时期、单位和脚注。规范数字用Decimal字符串，区分空白/unknown/真实0，保留币种与量纲；仅明确同维单位做换算，不推测汇率。

比较和聚合必须确认口径、所需格与集合覆盖；总计行不能再次加到分项中。百分比差值与相对增长区分，分母0或负基期未定口径不编普通增长率。公式与每个操作数的原值/单位/位置可重放。

图例、轴、标题和单位属于必要视觉证据。只有大致曲线或柱高时，不产生未经原标注/源表支撑的精确数值gold。源CSV用于审核但不进入visual_only输入；图片描述如含答案也属于文字证据，不能仍称纯视觉。

### 6.3 去重、家族与分区

文件字节哈希做精确去重，图像感知哈希与文本近重复作候选筛查。可从64位pHash距离≤6、文本5-gram Jaccard≥0.85等开发起点试验，需用本批资料校准并人工复核，不把阈值当普适定律。

归并同源版本/翻译/扫描/截图、同图多题及同合成模板谱系。跨数据集出现同一原文也须归同家族。保留多个原始出处，不因文字相同就删除来源或消除真实冲突。

家族分配先于出题与变体；记录固定seed与映射，之后不逐行随机划分。若家族冲突无法解决，将受影响条目隔离或重新划分并升级数据版本。公开原test只作external_test；smoke全部家族不进入正式dev/test。允许在正式train中保留已用过的smoke来源时明确标seen_in_smoke，不将其计为新的独立评测资料。

### 6.4 标签、难例与输入预算

每次改变材料，重新检查对象/时期/指标/单位、答案、引用与状态。删除块后检查原图、图注、OCR或计算结果是否仍透露答案。对明确要求删除但截图仍可答的样例，不能标缺证。

标准答案的判断基于最终可见输入。统一gold含答案，但模型user输入不得含gold、审核解释、原QA label、答案文件名、隐藏表格真值或用于纠错的清晰原图。

小模型和正式模型分别用真实processor计数：记录完整提示、问题、来源与图像展开、输出预留和有效监督长度。不能用字符数或通用每图token值冒充实测。超限优先重组无关材料或换更合适样本；删了必要证据则重新标注，而非沿用旧gold。

若图像缩放使答案无法辨认，就不能继续沿用清晰图的确定标签。原始规范案例可共用，编码产物按model_id/processor_revision/template/budget版本分目录，不能把2B编码文件当作9B必然兼容。

## 7. 清洗与审核日志

cleaning_log每次变更一行，至少有case_id或asset_id、stage、rule_id、before_hash、after_hash、action(keep/modify/quarantine/reject)、reason_code、detail、operator_type、timestamp。大段原文另存，不把日志变成不可审查的聊天记录。

建议稳定reason_code：FILE_UNREADABLE、IMAGE_MISSING、SOURCE_UNVERIFIED、OCR_REVIEW、TABLE_ALIGNMENT、UNIT_AMBIGUOUS、DUPLICATE、CROSS_SPLIT_FAMILY、ANSWER_LEAKAGE、LABEL_MISMATCH、INPUT_TOO_LONG、NO_SUPERVISION、REQUIRES_REVIEW。

quarantine记录问题对象、路径、原因、是否可修、待谁确认；不得在主训练文件中保留半成品但标accepted。review_log记录实际检查方法、审查对象与结论，修改后再次核验。

quality_report给出原始候选→可获取→可打开→去重→已标注→accepted/待审/拒绝→预算可用的实际数量；不同阶段对象粒度不同要注明，不能拿页数和题数相减当流失率。按资料、语言、模式和状态统计，并给具体错误与修复例。

项目的数据处理说明应引用真实日志，解释家族划分、视觉答案泄漏防护、空值与OCR纠错，以及噪声过滤和困难案例保留。计划规则与实际执行分别记录，清洗率、错误率和样本规模均从可重放结果统计。

## 8. 最终验收清单

1. 清单、实际文件、case与来源/资产引用全闭合；没有外链占位或伪造哈希。
2. train/dev/test与smoke/正式test家族检查通过，官方原split可回查。
3. 问题、可见证据、gold状态/数值/引用一致，图片模式没有隐藏标签泄漏。
4. accepted样本的程序/人工核验依据真实，未做的工作明确保留pending。
5. cases和报告都是有效UTF-8 JSON/JSONL，必要坐标/单位/图像顺序可检查。
6. 清洗日志、隔离清单、划分与checksums可复现，实际数量满足目标或明确partial及缺口。
7. 最后给交付文件列表与使用说明，不只回答“已完成”。实际训练、显存测量与效果指标不属于采集任务，不能一并声称完成。
