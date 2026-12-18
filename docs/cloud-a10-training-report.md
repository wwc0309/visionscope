# 云端 NVIDIA A10 8B SFT 训练与固定证据对照报告

本报告记录 `cloud-a10-run2` 在 ModelScope 免费 `NVIDIA A10` 云端实例上的实际训练配置、内存/吞吐优化、训练轨迹以及留出测试集（`test`）同基座 `base / adapter` 对照结果。原有 `training/configs/formal.example.json`、`run_training.py` 与 `data/sft` 保持不变。

## 1. 环境、数据与模型身份

- **硬件与实例**：`NVIDIA A10`（实机 `23028 MiB` 总显存，`22.07 GiB` CUDA 可用），驱动 `580.178.04`。
- **软件栈**：`Python 3.12.13`、`torch 2.9.1+cu128`、`torchvision 0.24.1`、`transformers 4.57.6`、`peft 0.17.1`、`accelerate 1.11.0`、`PyMuPDF 1.28.2`。
- **数据集**：`data/sft`（`package_hash`: `3d797392c3ac88fa57a6933944b90f771407b4ed270600c51d95005f03f1b7fc`），`train=1899`、`dev=370`、`test=363`，`training.audit --require-release` 返回 `release_ready=true`。
- **基座模型**：`Qwen/Qwen3-VL-8B-Instruct`（`bfloat16`，来源 `modelscope:Qwen/Qwen3-VL-8B-Instruct@master`，登记快照指纹 `40a190d249f18504287a310b16940fe7e251ac0f`，文件校验清单见 [model-identity.json](./experiments/cloud-a10-run2/model-identity.json)）。
- **配置模板**：[cloud-a10.example.json](../training/configs/cloud-a10.example.json)（与正式模板同为 `rank=8`、`alpha=16`、`lr=1e-4`、`max_steps=950`、`gradient_accumulation=4`、`max_length=4096`、`output_reserve=768`、`max_pixels=262144`、`max_images=2`、`task_mode="mixed"`，仅将 `eval_steps` 与 `checkpoint_steps` 设为 `100`）。

## 2. 预检、OOM 定位与等价优化

- **预检与极端样本压测**：全量 `2,269` 条（`train + dev`）编码检查通过，实际最长为 `2,985` tokens（`paper_arxiv_2301.00546_0_generate`，`0` 张图）。两步短跑通过（峰值 `19.89 GiB`），但在 `22.30 GiB` A10 上对 `2,985` tokens 样本直接反向传播时触发 `CUDA OOM`（已占 `20.61 GiB`，试图分配 `1.69 GiB` 词表交叉熵梯度失败）。
- **等价显存优化**：在 [training/finetune.py](../training/finetune.py) 中加入 `slice_loss_inputs`，利用 `Qwen3VLForConditionalGeneration.forward` 原生 `logits_to_keep` 参数仅计算有效目标 token（`labels != -100`）及前一位预测位置的词表投影，并配合 `PYTORCH_ALLOC_CONF=expandable_segments:True`。实测 `LOSS_CHECK` 原版全序列与切片 `loss` 均为 `1.826273`（差值 `0.0`），最重 4 样本训练步峰值显存降至 `17.92 GiB`。
- **开发集预编码缓存**：实测 `370` 条 `dev` 前向推理单次耗时约 `697.3s`（`~11.6 分钟`）。在 `train_loop` 预编码缓存 `prepared_dev` 并设 `eval_steps=100` / `checkpoint_steps=100`（共 10 次评测），兼顾单次 `4 小时`实例窗口与选点精度。

## 3. 正式 950 步训练结果

![云端 A10 8B SFT 训练与开发集损失曲线](./assets/cloud-a10-loss-curve.png)

- **运行状态**：`status=completed`，一次跑完 `950` 步，零 OOM；总耗时 `15,020.49s`（约 `4.17 小时`），全程峰值显存 `17.98 GiB`（`19,309,095,424` 字节）。
- **参数冻结校验**：`total_parameters=8,770,957,552`，`trainable_parameters=3,833,856`（`0.044%`，`144` 个语言层 `q_proj/v_proj` LoRA 张量），`frozen_parameters_unchanged=true`，`nonzero_gradient_steps=950`。
- **开发集损失轨迹（微调前基线 `1.0786`）**：`100→0.3306`、`200→0.3118`、`300→0.3091`、`400→0.3187`、`500→0.3180`、`600→0.3062`、`700→0.3099`、**`800→0.3027`（`best_step`）**、`900→0.3106`、`950→0.3177`。原始逐步日志见 [steps.jsonl](./experiments/cloud-a10-run2/steps.jsonl)。
- **最终产物校验**：最佳适配器位于本地 `var/runs/cloud-a10-run2/training/adapter/`，`adapter_model.safetensors` SHA-256 为 `8a93b773c0973d0c477488cd23ed7925c51734f09db707c74fb67cf7268ea9b3`，`adapter_config.json` SHA-256 为 `9955f31777c3b27c0947ffb5d70248506ba25b6ca36073cacfbf129bd1c9a35b`（遵循 `.gitignore`，二进制权重及 `checkpoints/` 保留在 `var/` 目录之外）。

## 4. `test` 测试集（363 题）同基座 `base / adapter` 对照

![test 363 题同基座自动指标与盲评语义对比](./assets/cloud-a10-test-comparison.png)

同基座 `Qwen/Qwen3-VL-8B-Instruct` 固定证据生成评测结果（原始报告见 [evaluation.json](./experiments/cloud-a10-run2/evaluation.json)）：

### `generate` 任务（203 题）

| 指标 | `base` | `adapter` |
|---|---|---|
| `json_syntax` | `57.14%` | **`100.0%`（203/203）** |
| `json_valid` / `schema_valid` | `43.35%` | **`100.0%`（203/203）** |
| `citation_valid` | `43.35%` | **`100.0%`（203/203）** |
| `citation_set_f1` | `0.3941` | **`1.0000`** |
| `numeric_fact_correct`（3 题适用） | `0` 题过 Schema | **`3/3（100.0%）`** |
| `unit_correct`（3 题适用） | `0` 题过 Schema | **`3/3（100.0%）`** |
| `claims_exact`（字面精确匹配） | `0.0%` | `0.49%`（`1/203`） |

### `assess` 任务（160 题）

> 注：`base` 仅 `103/160` 题通过 `schema_valid` 进入细项诊断分母；`adapter` 为 `160/160` 全量进入。

| 指标 | `base`（过 Schema 子集 / 折算全集） | `adapter` |
|---|---|---|
| `json_syntax` | `94.38%` | **`100.0%`（160/160）** |
| `schema_valid` | `64.38%`（103/160） | **`100.0%`（160/160）** |
| `status_exact` | `68.93%`（71/103，折算 `44.38%`） | **`97.50%`（156/160）** |
| `quote_valid` | `52.43%`（54/103，折算 `33.75%`） | **`94.38%`（151/160）** |
| `missing_exact` | `47.57%`（49/103，折算 `30.63%`） | **`100.0%`（160/160）** |

## 5. `generate` 全量盲评与 `assess` 异常核查（`semantic_review`）

围绕固定证据 `test` 集，依据 `data/sft/annotations/semantic_rubrics.jsonl`、证据文本与 PNG 原图，对 `generate` 全量 **`203` 题**执行剥离格式壳后的 Blind A/B 盲评，并对 `assess` 全部 **`13` 道未全满分样本**逐题复核（原始盲评记录留存于 `var/reviews/cloud-a10-test-semantic/`，摘要见 [semantic_review_summary.json](./experiments/cloud-a10-run2/semantic_review_summary.json) 与 [semantic_review_report.md](./experiments/cloud-a10-run2/semantic_review_report.md)）：

- **`generate`（`203` 题）盲评对比**：
  - 盲评净胜：`adapter` 胜 `66` 题 vs `base` 胜 `30` 题（平局 `107` 题）。
  - 核心指标（`base` → `adapter`）：核心事实完全命中 `72.91%` → **`84.73%`**、幻觉率 `4.43%`（`9` 题）→ **`1.48%`（`3` 题）**、误拒答 `9.36%`（`19` 题）→ **`0.0%`（`0` 题）**、引用语义支持 `86.21%` → **`98.03%`**。
  - 剥离格式壳纯内容合格率（`full + clean`）：`68.47%` → **`82.76%`**；合并严格 Schema 与引用语义后的端到端可用率：`23.15%`（`47/203`）→ **`82.76%`（`168/203`）**。
  - **模态拆解**：在纯文本（`130` 题）上，`base` 内容本身已达 `86.15%`（端到端因格式错仅 `25.38%`），`adapter` 内容升至 `90.77%`、端到端 `90.77%`；而在**带图题目（`73` 题）**上，`base` 因忽略图片 `e002` 产生 `19` 次虚假拒答（`26.03%`）与 `8` 次幻觉，纯内容仅 `36.99%`、`adapter` 跃升至 **`68.49%`**（盲评净胜 `45` 比 `8`）。
- **`assess`（`13` 题异常全查）**：
  - `4` 题 `status_exact=False` 中有 `3` 题集中在少数类 `uncertain`（训练集仅 `80` 条），其中两题经读原图确认为图片严重模糊；
  - `9` 题 `quote_valid=False` 中有 `7` 题属于换行/双空格规范化或 PDF 连字符 `ﬁ` 拆分导致的严格子串失配，`1` 题多补了图片 `e002` 续句，`1` 题引错相邻句。

## 6. 范围边界与待完成项

- 本报告属于**固定证据条件**下的回答侧与证据判断侧微调对照，不等同于完整 RAG 检索端到端指标。
- `dev` 集（370 题）同基座生成对照尚待后续补跑；原 `evaluation.json` 文件保持未改动，`semantic_review` 结果独立归档。
