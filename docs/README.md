# VisionScope 文档导航

VisionScope 是面向 PDF、扫描件与图片的多模态文档智能体。本文是使用指南与开发规格的统一入口；项目介绍与最短运行步骤见[项目首页](../README.md)。

## 按任务阅读

| 你要做什么 | 建议顺序 |
|---|---|
| 第一次在本机运行 | [环境与模型准备](setup.md) → [Web 使用说明](../frontend/README.md) → [故障排查](troubleshooting.md) |
| 通过命令行建库与提问 | [环境与模型准备](setup.md) → [离线建库与验证](offline-validation.md) |
| 接入 HTTP 客户端 | [HTTP 服务](service-api.md) → [公共数据契约](contracts.md) |
| 理解或修改主流程 | [系统架构](architecture.md) → [模块规格索引](modules/README.md) → 下方专题 |
| 准备独立训练环境 | [GPU 环境](gpu-training-setup.md) → [正式训练操作](release-training.md) → [训练流程](training-workflow.md) |

## 建库：文件如何成为可查询知识

| 专题 | 文档 |
|---|---|
| 页面、版面、OCR 与统一区域准备 | [文档准备](document-preparation.md) |
| 正文阅读顺序、分块与图像表示 | [正文与图像](text-pipeline.md) |
| 表格结构、转录、质量与行组 | [表格准备](table-pipeline.md) |
| 规范材料事务保存及恢复 | [材料存储](prepared-storage.md) |
| BGE、Chinese-CLIP 与实际 token 预算 | [编码](encoding-pipeline.md) |
| SQLite 词项、向量与构建隔离 | [索引保存](index-storage.md) |
| 活动构建原子发布与查询固定快照 | [发布与快照](publication-snapshots.md) |

## 查询：如何形成可追溯回答

| 专题 | 文档 |
|---|---|
| 查询入口、调用预算、一轮补取及回答 | [查询全流程](query-workflow.md) |
| 所问事项、表格操作与条件 | [需求规划](query-planning.md) |
| BM25、BGE、CLIP 与加权 RRF | [混合召回](hybrid-retrieval.md) |
| 文本交叉编码、视觉子池与未评分状态 | [排序](reranking.md) |
| 同快照表格、连续行及截图关联 | [关联取证](evidence-expansion.md) |
| 最终材料、图像角色与充分性 | [证据组装](evidence-bundle.md) |
| 表格查询与计算的完整链路 | [工具总览](table-tools-guide.md) |
| 选格、单位、Decimal 与出处 | [查值和计算](table-calculation.md) |
| 显式跨表绑定与集合计算 | [跨表和集合](table-collections.md) |
| 显式联网、公开检索词与网页证据 | [联网模块](modules/web-search.md) |

## 数据、训练与评测

以下是操作与协议入口。训练产物、模型效果与端到端质量必须分别引用对应运行报告；安装成功、接口检查与固定示例不能替代效果评测。

| 专题 | 文档 |
|---|---|
| 数据目录与交付关系 | [数据文档](data/README.md)、[冻结数据入口](../data/sft/README.md) |
| 数据交付及训练输入 | [交付契约](data/delivery-contract.md)、[训练契约](data/training-contract.md) |
| 回答组件与生成侧训练分工 | [回答与训练契约](answering-training-contract.md) |
| LoRA 数据、执行、恢复与重载 | [训练流程](training-workflow.md) |
| 正式运行与环境准备 | [正式训练](release-training.md)、[GPU 环境](gpu-training-setup.md)、[PyCharm 操作](pycharm-training.md) |
| 云端 A10 8B 实验报告 | [云端 A10 8B 训练与评测报告](cloud-a10-training-report.md) |
| 分层指标与比较口径 | [评测说明](evaluation.md) |

## 维护约定

- 使用步骤以本目录的操作指南为入口，字段和状态查[公共数据契约](contracts.md)，职责和验收条件查[模块规格](modules/README.md)。实际入口以源码 `bootstrap.py`、`cli.py` 和 `api/` 为准。
- 模块规格包含验收目标，出现验收条目不代表已经在全部环境验证。具体机器、真实权重、联网调用和指标以对应报告为准。
- API 当前是单工作区、单进程、同步建库；`job_id` 用于保存及读取任务状态，不表示已部署异步队列。网页会话记录不等同于服务端长期对话记忆。
- 本地运行与公网上线分开验收；部署边界见[运行与部署](modules/deployment.md)。
