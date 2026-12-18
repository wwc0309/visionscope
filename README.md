# VisionScope · 多模态文档智能体

面向 PDF、扫描件和图片资料，统一解析文字、表格与图像，通过混合检索和工具调用组织证据，完成文档问答、跨表计算与原文定位。

[快速开始](#快速开始) · [系统架构](#系统架构) · [项目结构](#项目结构) · [文档](#文档)

![VisionScope 文档库、问答与证据预览界面](./docs/assets/visionscope-workspace.png)

*实际界面截图，使用固定示例材料展示文档选择、回答引用与原页高亮。*

上传资料并选择查询范围，输入问题或附图；阅读回答后，可点击引用返回原页、区域截图或网页出处，核对结论依据。

## 能力概览

| 能力 | 实现方式 |
|---|---|
| **多模态文档理解** | 结合 PDF 原生文字、版面分析与区域 OCR，保留阅读顺序、图片和来源位置；支持 PDF、PNG、JPEG。 |
| **表格理解与计算** | 建库时统一保存表格结构、格值、单位和截图；查询时执行查值、跨表比较、集合与比率计算，保留操作数和公式。 |
| **混合证据检索** | BM25 匹配精确词，BGE 补充语义，Chinese-CLIP 召回视觉材料；结合排名融合、文本重排与关联取证组织候选。 |
| **证据约束回答** | 根据实际输入材料检查支持范围，对部分可答、缺证、冲突和不确定分别处理，回答附对应来源。 |
| **联网与来源核对** | 显式开启联网后补充公开资料，区分网页摘要与正文并记录时间；界面支持实际引用的整页／区域预览、缩放和位置高亮。 |

## 快速开始

### 运行网页

准备 Python 3.11 环境，以及 Node.js 20.19+（20.x）或 22.12+。生成支持本地模型与兼容 Chat Completions 的 HTTP 服务。

本地推理需提前下载所选固定版本的完整模型文件，包括权重、分词器和图像预处理配置；项目代码会从这些配套文件中加载 processor（输入预处理器）。使用 HTTP 推理服务时，本地仍需准备与服务模型匹配的预处理文件，用于检查输入长度和预算。模型清单、下载方式与配置示例见 [环境与模型准备](./docs/setup.md)。

在项目根目录创建环境并安装应用依赖：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[api,generation,encoding,indexing,ocr]"
```

构建网页：

```powershell
cd frontend
npm ci
npm run build
cd ..
```

按 [环境与模型准备](./docs/setup.md) 和 [.env.example](./.env.example)，将所选模型与配套预处理器的名称、固定版本、运行设备及工作区令牌填写为**进程环境变量**，供项目代码加载使用，然后启动：

```powershell
.\.venv\Scripts\python.exe run_web.py --check
.\.venv\Scripts\python.exe run_web.py
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)，点击“连接工作区”并输入配置的令牌，即可上传文档、选择范围、提问和查看证据。页面与 API 共用一个端口，构建后无需常驻 Node 服务。

`.env.example` 提供配置字段，程序不自动加载该文件；`--check` 只检查启动配置。前端开发、模型准备和完整操作见 [Web 使用说明](./frontend/README.md) 与 [HTTP 服务说明](./docs/service-api.md)。

### 使用命令行

也可在同一环境和运行配置下，直接从本地文件建库：

```powershell
.\.venv\Scripts\python.exe -m visionscope ingest "path/to/document.pdf"
.\.venv\Scripts\python.exe -m visionscope documents
.\.venv\Scripts\python.exe -m visionscope ask --doc <doc_id> --question "两款设备的重量相差多少？"
```

将 `<doc_id>` 替换为实际发布的文档 ID。更多命令及本地／HTTP 模型配置见 [离线建库与验证](./docs/offline-validation.md)。

## 系统架构

系统采用模块化单体，将文档建库、证据查询和离线实验分开组织。网页、API 与 CLI 复用同一套应用用例。

```mermaid
flowchart TB
    subgraph Ingest["文档建库"]
        A["PDF / 扫描件 / 图片"] --> B["页面、版面与按需 OCR"]
        B --> C["规范表格、正文块与视觉资源"]
        C --> D["文字 / 图像编码与索引"]
        D --> E["校验发布与持久知识库"]
    end

    subgraph Query["证据查询"]
        F["问题、资料范围与可选附图"] --> G["固定快照下混合召回与重排"]
        G --> H["关联取证与表格工具"]
        H --> I["实际图文证据与预算检查"]
        W["显式启用的联网检索"] --> I
        I --> J["充分性判断"]
        J --> K["回答、引用与主张核对"]
        J --> L["按明确缺项有界补取"]
        L --> G
    end

    E --> G
```

- **建库准备可复用知识**：表格结构在上传时恢复，内容和截图共同保存，查询复用规范结果。
- **查询固定资料版本**：文档与派生索引校验后发布，每次查询使用固定快照，避免更新过程中混用不同版本。
- **回答依据实际证据**：必要表头、单位、图片及计算操作数共同组织，材料变化后重新判断支持范围。

模块边界见 [系统架构](./docs/architecture.md)，详细链路见 [查询与回答](./docs/query-workflow.md) 和 [表格处理流程](./docs/table-pipeline.md)。

## 数据与微调

- **固定证据数据**：[data/sft/README.md](./data/sft/README.md) 整理带页码、图文证据绑定与缺项/冲突标注的 SFT 样本集，见 [数据与训练契约](./docs/answering-training-contract.md)。
- **独立离线训练**：`training/` 提供数据准备、预检查、LoRA 微调与对照评测脚本，工作流与 GPU 环境说明见 [训练流程](./docs/training-workflow.md) 与 [GPU 训练配置](./docs/gpu-training-setup.md)。

## 评测

- **分层评测与基线回归**：`evaluation/` 区分无模型端到端回放（`replay.py`）与指标统计（`metrics.py`），详细方案见 [评测说明](./docs/evaluation.md) 与 [发布验证](./docs/release-training.md)。
- **单元与接口测试**：使用 `python -m unittest discover -s tests -v` 运行规划策略、建库/表格计算、快照隔离与 HTTP 安全边界测试。
- **固定证据 8B 微调对照（Cloud A10，留出 `test` 集 363 题）**：在 `Qwen/Qwen3-VL-8B-Instruct` 上执行 950 步语言侧 LoRA 微调（`best_step=800`、`dev_loss` 由 `1.0786` 降至 `0.3027`，峰值显存 `17.98 GiB`）。同基座对比中：`generate`（203 题）`json_valid` 与 `citation_valid` 由 `43.35%` 升至 `100.0%`，`citation_set_f1` 由 `0.3941` 升至 `1.0000`；`assess`（160 题）`schema_valid` 由 `64.38%` 升至 `100.0%`、`status_exact` 由 `44.38%`（全集折算）升至 `97.50%`；经 `generate` 全量 `203` 题 Blind A/B 盲评，`adapter` 净胜 `66` 比 `30`（平局 `107`），纯内容完全命中且无幻觉率由 `68.47%` 升至 `82.76%`（其中 `73` 题带图样本由 `36.99%` 升至 `68.49%`，虚假拒答由 `26.03%` 降至 `0.0%`），端到端可用率由 `23.15%` 升至 `82.76%`。该结果属于固定证据评测，不等同于完整 RAG 端到端指标；详情与原始日志见[云端 A10 8B 训练与评测报告](./docs/cloud-a10-training-report.md)。

![云端 A10 8B SFT 训练与开发集损失曲线](./docs/assets/cloud-a10-loss-curve.png)

![test 363 题同基座自动指标与盲评语义对比](./docs/assets/cloud-a10-test-comparison.png)

## 项目结构

```text
src/visionscope/
  domain/           # 公共数据结构与接口
  application/      # 建库、查询和来源访问用例
  ingestion/        # 页面、OCR、表格与分块
  knowledge/        # 持久知识、构建发布与查询快照
  retrieval/        # 混合召回、融合、排序与关联取证
  tools/            # 表格计算和联网搜索
  answering/        # 问题规划、证据准备、充分性与回答
  infrastructure/   # 模型、解析、存储和网络适配
  api/              # HTTP 访问入口
  bootstrap.py      # 配置与组件装配
  cli.py            # 命令行入口
tests/              # 单元、契约与接口安全测试
frontend/           # 文档库、问答和证据预览
training/           # 独立离线训练
evaluation/         # 分层评测
data/sft/           # 固定证据数据
docs/               # 使用说明、架构和模块文档
```

## 文档

| 入口 | 内容 |
|---|---|
| [完整文档导航](./docs/README.md) | 按运行、开发、数据与实验任务查找说明 |
| [环境与模型准备](./docs/setup.md) · [故障排查](./docs/troubleshooting.md) | 模型文件、processor、缓存、环境变量与分级检查 |
| [Web 使用说明](./frontend/README.md) | 页面操作、前端开发与同源运行 |
| [HTTP 服务说明](./docs/service-api.md) | 环境配置、认证、上传查询和来源接口 |
| [离线建库与验证](./docs/offline-validation.md) | 本地文件、命令行和模型配置 |
| [系统架构与模块规格](./docs/architecture.md) · [模块索引](./docs/modules/README.md) | 模块职责、协作与输入输出 |
| [表格处理与工具](./docs/table-pipeline.md) · [计算链路](./docs/table-tools-guide.md) | 网格、OCR、行组、选格与计算 |
| [查询与证据流程](./docs/query-workflow.md) · [证据组装](./docs/evidence-bundle.md) | 召回、工具、预算、充分性与回答 |
| [公共数据契约](./docs/contracts.md) | 文档、证据、来源与状态定义 |
