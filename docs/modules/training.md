# training：证据评估与生成侧SFT

离线训练复用线上assess/generate协议，采用固定证据直接监督；不训练检索器、不在批次内运行RAG。模型、processor与LoRA目标层固定并记录。

## 流程

1. 验收来源、资产、分区、审核标签和任务覆盖。候选案例不直接进入训练。
2. 冻结模型提交并下载完整快照，在目标GPU核对驱动、原生前后向及processor实际预算。
3. 用真实图文模板编码，仅assistant目标参与loss，不静默截断。
4. 单卡微批1、梯度累积，检查梯度与冻结参数；开发集loss选最佳适配器。
5. 在更新边界保存优化器、随机数、抽样位置和模型；相同配置/数据/代码/依赖恢复。
6. 新进程重载适配器，同输入比较base/adapter，随后执行完整查询回归。

## 输入输出

输入为CasePackage和RunConfig。输出包含run_manifest.json、encoding_report.json、steps.jsonl、adapter、processor、checkpoints和最新提交指针。task_mode=generate兼容2B验证；mixed要求train/dev同时具备assess与generate。

正式候选8B与2B使用同模型族的语言q/v LoRA；更换模型先核对目标层及实际资源，不跨基座混用适配器。数值计算和最终状态模板由业务层执行。

[训练流程](../training-workflow.md)、[正式操作](../release-training.md)、[数据契约](../data/training-contract.md)、[回答职责](../answering-training-contract.md)。
