# 回答模块与后训练职责

## 正式链路

1. QueryPlanner拆解可计算需求与选择条件。歧义先澄清，多项需求应保留各自target，不能只判断其中一项就宣称整问齐全。
2. 检索与EvidencePreparer提供实际可见的图文材料。TableCalculator执行有界计算和单位换算，模型不重写算术结果。
3. EvidencePolicy处理确定性工具支持；SemanticAssessor仅评估允许的question或operation_N目标，输出supported/partial/missing/conflict/uncertain及真实引用/片段。规则阻断不能由模型升级。
4. AnswerComposer仅对获支持目标生成claims，并进行逐项核对；缺项与冲突由外层状态、逐操作覆盖和规则模板组织为最终AnswerResponse。无支持时返回明确材料不足。
5. 引用存在只表示ID合法。主张是否由引用支持由verify及独立语义评测核对。

## 训练任务

| model_task | 输入 | 目标 | 不负责 |
|---|---|---|---|
| generate（兼容既有案例默认值） | input与allowed_findings | claims：target、text、evidence_ids | 自行检索、决定允许范围、输出最终AnswerResponse |
| assess | input与targets | findings：target、status、evidence_ids、quotes、missing | 修改工具结果、搜索、编造原文 |

正式配置task_mode=mixed训练同一语言侧LoRA的两种任务；旧smoke保持generate。离线assessment以question作为目标，partial必须携带已支持部分的引用和明确的missing列表；单一原子operation_N不使用partial。完整查询中也验收部分作答。

支持、部分支持、缺证、冲突和不确定的评估案例都需交付。generate可训练partial案例的有证据结论，但其gold.missing不进入claims；最终缺项说明由assessment的missing、工具支持状态和组合层共同产生。训练记录保留完整gold用于审核，不把它作为输入提供。

## 发布要求

SFT适配器不接管QueryPlanner、TableCalculator或verify。配置、模型提交、processor预算及适配器哈希可追溯；更换模型先验证语言q/v目标层数量。API输出是最终可读answer及引用，训练JSON不是直接给终端用户的聊天界面。
