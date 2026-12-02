# SFT训练工作流

训练与在线检索独立组织：案例直接提供已经冻结并核验的证据，不在每个训练批次执行RAG。线上继续保留解析、召回、计算、状态判断和引用核对。

## 入口与交付

| 模块 | 输入 | 输出 |
|---|---|---|
| run_training.py | 冻结数据和手动下载的模型 | 检查、短跑、正式训练及配对评测 |
| training.audit | 标准交付包 | 来源/分区/审核准入/任务覆盖报告 |
| training.preflight | 目标环境、可选配置及数据 | 驱动/算子/实际输入预算/两步短跑记录 |
| training.finetune | train/dev、固定配置 | 最佳LoRA、processor、日志、可恢复检查点 |
| training.evaluate | 冻结dev/test及适配器 | base/adapter原始回答、可读对照和分项评分 |
| evaluation.replay | 已有运行及显式人工标注 | 独立复评分版本，不重新推理 |
| evaluation.runner | 已发布文档与真实doc_id案例 | 完整查询回答、阶段轨迹和指标 |

## 任务和配置

旧小规模配置为task_mode=generate，正式配置为mixed，同时训练assess与generate。两者分别对应证据状态和受支持结论；最终用户答案由组合层生成。训练只更新语言层q/v LoRA，视觉编码器、连接器和基座冻结。

本轮使用Qwen3-VL-8B-Instruct，训练集1899条、开发370条、测试363条，数据位于data/sft。配置的revision必须是真实40位提交。数据量、步数、图像和上下文预算以正式数据及目标卡实测确定。

[正式GPU操作、断点恢复与发布](release-training.md) · [回答职责](answering-training-contract.md) · [数据交付](data/training-contract.md) · [效果评测](evaluation.md)
