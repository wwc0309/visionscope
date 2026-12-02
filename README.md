# VisionScope

面向 PDF、扫描件和图片资料的多模态检索问答系统。通过统一的文档表示与混合检索，组织文字、表格和图像证据，支持来源定位、表格计算及可选联网检索。

## 项目结构

```text
src/visionscope/
  domain/           # 公共数据结构与接口
  application/      # 建库、查询及来源访问用例
  ingestion/        # 文档准备、表格规范化与分块
  knowledge/        # 构建发布与固定查询快照
  retrieval/        # 多路召回、融合与排序
  tools/            # 表格计算与联网搜索
  answering/        # 问题规划、证据准备、充分性与回答
  infrastructure/   # 模型、解析、存储和HTTP适配
  api/              # HTTP访问入口
  bootstrap.py      # 组件装配与生命周期
  cli.py            # 命令行入口
training/           # 数据验收、评估/生成LoRA及断点恢复
evaluation/         # 分层评测与实验运行
data/sft/           # 冻结训练数据、必要图片、来源及分区
docs/               # 架构、数据契约和模块规格
```

## 核心设计

- 结合原生文字、区域OCR和视觉资源，处理PDF、扫描页与常见图片。
- 统一保存表格结构和截图，为文字检索、计算及复查提供同一份底稿。
- 在选定文档范围内进行关键词、语义和图文检索，保留多来源证据。
- 依据实际材料进行回答、部分作答和冲突说明，并返回对应来源。
- 显式启用联网后补充公开资料，保留网页出处和时间。
- 通过分层评测与同基座LoRA对照，检验工程改进和生成侧适配效果。

## 系统流程

建库与查询分别组织：建库将文档转换为带来源的规范资料，查询在指定文档范围内组织证据、执行工具并生成回答。

```mermaid
flowchart LR
    subgraph Ingest[文档建库]
        A[PDF / 扫描件 / 图片] --> B[页面与区域解析]
        B --> C[规范表格与检索块]
        C --> D[编码、索引与构建发布]
    end
    subgraph Query[证据问答]
        E[问题与文档范围] --> F[混合检索与排序]
        F --> G[证据组织与充分性判断]
        G --> H[回答与来源引用]
        T[表格查值与计算] --> G
        W[可选联网检索] --> G
    end
    D --> F
```

完整模块边界、工具触发条件及查询预算见[系统架构](./docs/architecture.md)。

本地文件可通过命令行完成建库和问答，无需网页入口。小模型环境检查、本地/HTTP生成配置及用例命令见[离线验证指南](./docs/offline-validation.md)。

仓库包含2632条冻结SFT记录：训练1899条、开发370条、测试363条，支持assess/generate混合监督。来源、清洗与分区见[数据说明](./docs/data/README.md)。

生成侧采用独立离线LoRA流程，支持固定证据转换、语言层参数训练、适配器保存重载与同基座配对评测，见[SFT运行指南](./docs/training-workflow.md)。

正式训练使用固定模型提交、独立配置和数据分区，支持检查点恢复与同基座前后对照；RTX PRO 5000 Blackwell操作见[正式训练流程](./docs/release-training.md)。

目标电脑拉取仓库后，按[安装与训练步骤](./docs/release-training.md)创建环境、手动准备模型，在PyCharm右键运行run_training.py。

回答前将原文、原图及计算结果组织为带来源和版本的实际证据。计算与全部操作数共同保留，按完整输入预算选择，再区分支持、缺项与冲突，见[最终证据流程](./docs/evidence-bundle.md)。

查询通过统一工作流连接规则/模型规划、混合检索、工具、语义评估、回答和引用检查；共享调用额度并限制一轮补取。支持会话附图与显式启用的网页证据，运行配置、完整流程及来源边界见[查询与回答](./docs/query-workflow.md)。

## 表格处理流程

原生表线与截图结构识别输出统一网格；OCR提供文字和位置，规范化阶段关联单元格，保留合并关系、原始材料、数值单位及来源截图。

```mermaid
flowchart TD
    A[表格区域] --> B[PDF 原生表线提取]
    A --> C[截图结构模型]
    B --> D[TableGrid：行列、跨度与位置]
    C --> D
    A --> E[区域 OCR：文字与位置]
    D --> F[关联文字与单元格]
    E --> F
    F --> S[配置选择：明确配置 / 规则候选]
    S --> G[TableRecord：表头、数值、单位与来源]
    G --> R[表格行组：重复表头、单位与来源]
    A --> I[截图视觉块]
    G --> I
```

表格结构在建库阶段准备，按问题查值和计算由查询阶段的表格工具执行。详见[文档准备规格](./docs/modules/ingestion.md)和[公共数据契约](./docs/contracts.md)。

## 文档

- [系统架构](./docs/architecture.md)：模块职责、建库与查询流程。
- [文档准备流程](./docs/document-preparation.md)：按需OCR、标题与图注来源、图文材料组装和完整性校验。
- [规范材料保存](./docs/prepared-storage.md)：事务写入、构建隔离、类型恢复与按块/表读取。
- [文本与图像编码](./docs/encoding-pipeline.md)：真实token预算、BGE与CLIP分流、空间身份和块映射。
- [索引保存与搜索](./docs/index-storage.md)：向量字节、中文词项/BM25、构建隔离及单路搜索。
- [发布与查询快照](./docs/publication-snapshots.md)：完整校验、活动版本原子切换与固定范围读取。
- [三路召回与融合](./docs/hybrid-retrieval.md)：查询编码、15/20/10候选预算、加权RRF及来源轨迹。
- [重排与视觉候选](./docs/reranking.md)：完整句对评分、未评分材料保留及区域图/页图预算。
- [表格关联取证](./docs/evidence-expansion.md)：同表邻组/截图、有界补取与来源轨迹。
- [问题需求规划](./docs/query-planning.md)：原文选择条件、明确查值/差额与歧义分流。
- [表格选格与计算](./docs/table-calculation.md)：唯一操作数、格级校验、Decimal与换算来源。
- [跨表与集合计算](./docs/table-collections.md)：逐需求绑定、集合边界、平均舍入及并列极值。
- [表格与计算总览](./docs/table-tools-guide.md)：建库到查询全流程、全部固定操作及执行约束。
- [表格处理流程](./docs/table-pipeline.md)：结构路由、OCR复用、行组与视觉表示、降级及续表候选。
- [正文分块流程](./docs/text-pipeline.md)：区域归属、段落边界、标题预算、重叠与来源范围。
- [公共数据契约](./docs/contracts.md)：对象字段、来源、状态和错误定义。
- [模块规格](./docs/modules/README.md)：各模块工作流程、输入输出与验收条件。

## 开发环境

Python 3.11 及以上，采用 `src` 包布局。模型推理、文档解析和存储通过独立适配器接入，离线训练与在线服务分别组织。

## SFT验证与效果评测

手动准备模型和数据后，可在PyCharm直接右键运行根目录run_training.py，串联数据/硬件检查、训练恢复和微调前后对照，见[PyCharm训练入口](./docs/pycharm-training.md)。入口不自动下载模型。

已在RTX 3060 12GB上使用Qwen3-VL-2B-Instruct完成20步语言侧LoRA训练及独立进程重载评测。训练准入21条案例，其中14条含图片；检查集10条为5个任务的文字/图片配对。严格输出格式通过率由5/10提升到10/10，训练期间PyTorch记录的分配显存峰值约5.13GiB。该实验验证固定证据下的结构化输出遵循。

正式候选为同模型族8B，训练规模与预算由目标显卡短跑及后续数据验收确定。数据收集区分真实来源和合成资料，保留清洗、来源家族隔离及逐条审核；格式见[正式数据交付契约](./docs/data/training-contract.md)。

评测分开记录JSON语法、字段契约、引用ID、标注数值和单位，保留严格匹配；开放语义支持单独审核。输出包含原始逐题记录和可读answers.md，并提供完整查询评测入口，见[效果评测](./docs/evaluation.md)。

[回答与训练分工](./docs/answering-training-contract.md) · [HTTP服务与来源接口](./docs/service-api.md)
