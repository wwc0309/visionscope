# SFT任务与数据契约

正式数据位于data/sft，共2632条，按train/dev/test=1899/370/363冻结。数据组成及处理过程见[数据说明](README.md)。

沿用visionscope-case-v1：sources.jsonl、assets.jsonl、cases/train.jsonl、dev.jsonl、test.jsonl，以及原始资料、派生图、事实侧车和审核记录。每个来源家族只属于一个分区；同文档改名、截图、改写和版本变体随同一来源家族。

## 新增任务字段

model_task为generate或assess，默认generate。generation_eligible表示该案例允许进入声明的模型任务，不表示已经审核。assess案例的gold.findings须与线上SemanticFinding一致：

```json
{"target":"question","status":"conflict","evidence_ids":["e001","e002"],"quotes":[{"evidence_id":"e001","quote":"实际逐字片段一"},{"evidence_id":"e002","quote":"实际逐字片段二"}],"missing":[]}
```

该对象放在gold.findings数组中。gold.answer_status与status分别对应sufficient/supported、partial/partial、insufficient/missing、conflict/conflict、uncertain/uncertain。partial的missing必须列出缺失子问，其他状态missing为空。图片quote为空，但引用必须指向真实发送的图片。

每个train/dev/test均覆盖两种任务与五类assessment状态，另含partial生成和完整查询的部分作答案例。覆盖不同资料类型、领域、单位、数值分布和证据排列。提供evaluation_facts可进行数值单位评分；自由解释题保留独立人工标准，不伪造自动事实分数。

## 清洗与审核

保留原始字节；校验来源用途、资产SHA-256、PDF页/裁剪位置、表头单位、OCR错字与空值、问题可回答范围、引用逐字对应、图像可读性。去除仅表面改写的重复题与跨分区同源材料。合成内容明确标记synthetic，真实资料保留原出处及可训练用途；答案与审核附件不进入输入。

数据包按逐条审核状态准入，验收命令输出当前可用规模和各分区覆盖。已有候选数据保留其原始标签，后续收集形成新版本。

```powershell
.\.venv\Scripts\python.exe -m training.audit --package data/sft --output var/audits/sft.json --require-release
```

release_ready表示已完成当前结构、准入、任务与状态覆盖检查；逐题实验结果由training.evaluate另行生成。固定分区与来源记录随包发布。
