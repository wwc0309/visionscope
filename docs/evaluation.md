# 效果评测

## 固定证据回答

training.evaluate对同基座运行base和adapter，记录每题原始输入、实际图像、生成、正常结束标志、时延、显存及输入哈希；输出answers.md供阅读。

- 保留原严格claims_exact及旧格式评分，便于历史对照。
- diagnostics分开报告JSON语法、字段契约、引用ID存在性。
- assess另评状态精确匹配、逐字引用是否来自可见证据或图片引用是否为空；不能据此宣称语义支持正确。
- numeric_fact_correct/unit_correct只用于有显式evaluation_facts标注的标量查值。要求主体、指标、数值、单位和引用对应；支持单位别名及显式乘除换算。未标注、不可判断使用null，汇总保留分母。
- semantic_support保留人工审核入口，不默认给分；开放解释题不能用词重叠冒充正确率。

evaluation_facts示例：

```json
{"subject":"任务A","metric_aliases":["预计时长"],"value":"9","unit_aliases":["分钟","min","秒"],"unit_divisors":{"秒":60},"evidence_ids":["e001"]}
```

原始金标表述与生成句式不同，不一定是事实错误；严格指标与数值指标应同时呈现。

## 复算历史输出

```powershell
.\.venv\Scripts\python.exe -m evaluation.replay --run var/runs/evaluation/smoke-run1 --output var/reviews/smoke-rescore1
```

可选--annotations指向case_id到{facts:[...]}的人工标注对象。报告记录原始文件及标注哈希；只重新评分，不推理、不改原日志、不冒充新模型实验。

## 完整查询

先使用正式建库入口发布文档，再准备JSONL案例：

```json
{"case_id":"lookup-01","question":"任务A预计多久？","doc_ids":["实际已发布doc_id"],"source_mode":"local_only","expected":{"answer_status":"sufficient","required_phrases":["9"],"forbidden_phrases":[],"required_evidence_ids":[]}}
```

```powershell
.\.venv\Scripts\python.exe -m evaluation.runner --root . --cases var/evaluation/queries.jsonl --output var/runs/e2e/run1
```

输出逐题公开回答、内部阶段轨迹、来源和耗时，区分技术成功、回答状态、必须/禁止短语与引用覆盖。短语匹配不称为事实正确率；人工复核另记。冻结文件必须使用实际建库后的身份，不填虚构doc_id。

正式效果集覆盖不同资料领域、PDF/扫描件/图片、单值/计算/跨来源、缺证据、冲突、含干扰指令资料、联网开关及网页出处。检索Recall等指标需要块级相关性标注，不能由最终答案是否正确反推；尚未交付的标注不自动生成指标。

## 已有3060实验

Qwen3-VL-2B-Instruct，21条准入训练案例、20次更新、梯度累积4，在10条检查案例（5个任务的文字/图片配对）上严格格式从5/10到10/10。逐题数值语义检查显示两组均读出了对应数值，故当前收益主要为格式遵循，不能归因为事实正确率提升。

该记录属于固定证据实验，不是完整RAG测评。后续扩大数据与换用8B后重新生成独立运行结果。

## 云端 A10 8B 正式数据实验

在 ModelScope `NVIDIA A10`（`23028 MiB`）上对 `Qwen3-VL-8B-Instruct` 执行 950 步混合任务（`assess` + `generate`）LoRA 微调（`best_step=800`、`best_dev_loss=0.3027`，峰值显存 `17.98 GiB`）。在留出 `test` 集（363 题）同基座对照中：`generate`（203 题）`json_valid` 与 `citation_valid` 均从 `43.35%` 提升至 `100.0%`、`citation_set_f1` 从 `0.3941` 提升至 `1.0000`；`assess`（160 题）`schema_valid` 从 `64.38%` 提升至 `100.0%`、`status_exact` 从 `68.93%`（有效子集）/ `44.38%`（全集折算）提升至 `97.50%`、`quote_valid` 从 `52.43%` / `33.75%` 提升至 `94.38%`。

另依据 `semantic_rubrics.jsonl` 与原图对 `generate` 全量 203 题完成剥离格式壳后的 Blind A/B 盲评（`adapter` 胜 `66`、平局 `107`、`base` 胜 `30`）：纯内容完全命中且无幻觉率从 `68.47%` 提升至 `82.76%`（其中 `73` 题带图样本从 `36.99%` 提升至 `68.49%`，虚假拒答从 `19` 题降至 `0` 题），幻觉率从 `4.43%` 降至 `1.48%`；合并严格 Schema 与引用语义后的端到端可用率从 `23.15%` 提升至 `82.76%`。

该结果同样属于固定证据对照，`dev` 生成对照仍待后续补充；详细过程、优化方案、盲评统计与原始日志见[云端 A10 8B 训练报告](cloud-a10-training-report.md)。
