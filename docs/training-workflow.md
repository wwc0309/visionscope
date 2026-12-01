# 固定证据生成侧SFT

工程验证和后训练分别执行。工程以PDF/图片验证解析、检索、计算与回答；本入口直接读取核验后的问题和证据，训练模型输出带引用的claims。模型输入不包含gold、审核附件或原始QA答案，不在训练批次中运行RAG。

## 文件职责与数据流

| 文件 | 输入 | 输出 |
|---|---|---|
| `training/prepare.py` | 官方模型身份、配置模板及已有版本记录 | 固定模型缓存、smoke/probe配置；支持PyCharm直接运行 |
| `training/data.py` | canonical案例、来源、资产、审核与分区 | 准入结果、冻结消息、实际processor编码与assistant labels |
| `training/runtime.py` | 固定模型提交、设备、图像及上下文预算 | 同版本模型/processor、精确语言层LoRA目标与依赖信息 |
| `training/finetune.py` | 已验收train/dev与运行配置 | 按dev loss选择的适配器、processor、逐步日志和运行清单 |
| `training/evaluate.py` | 固定开发/检查材料与可选适配器 | 基座/适配器逐题配对结果、用量及自动指标 |

```mermaid
flowchart LR
    C[核验案例与资产] --> V[分区 / 来源 / 审核 / 引用校验]
    V --> P[冻结证据与生成提示]
    P --> E[真实processor编码 / 目标位置监督]
    E --> T[语言侧LoRA]
    T --> D[开发集loss选点]
    D --> S[适配器与运行清单]
    S --> R[新进程重载]
    R --> A[同证据基座 / 适配器配对评测]
```

## 环境与数据准备

从工程根目录运行。GPU环境先选择与驱动匹配的CUDA版PyTorch，再安装项目依赖；仅安装相同版本号不表示CUDA可用。[PyTorch官方安装表](https://pytorch.org/get-started/previous-versions/)

```powershell
python -m pip install -e ".[generation,training]"
python -m visionscope doctor
python -m training.data var/datasets/sft/smoke-v2
```

训练附加依赖固定PEFT 0.17.1、Accelerate 1.11.0，沿用Transformers 4.57.6。当前实现只加载Qwen3-VL系列；其他模型族需对应适配。数据规范见[共同交付契约](./data/delivery-contract.md)。

训练准入要求训练分区、非aux文件、accepted、generation_eligible以及所用来源training_allowed=true。来源用途待核查的材料仍可保留为候选，不绕过准入。原始计算题留作工程回归；若用于生成监督，应先加入可重放的核验计算结果，而不是让语言模型替代计算器。

v2机制包从实际源表重建图像输入，保留v1原件与修复日志。具体数量读取该包manifest和quality_report。正式数据扩展、人工审核及正式模型效果另按阶段记录；运行脚本不会把candidate自动改成accepted。

可先导出消息检查输入与监督，输出文件必须不存在：

```powershell
python -m training.data var/datasets/sft/smoke-v2 --split smoke_train --training --output var/datasets/processed/smoke-v2/train.jsonl
```

此导出含本机图像路径，迁移机器后从canonical包重新导出。训练命令直接读取原包，不依赖导出文件。冻结消息中的gold只供监督/审核；encode_record仅将messages送入prompt，把answer放在assistant目标位置。

## 配置与运行

将`training/configs/smoke.example.json`复制到`var/config/smoke.json`，把revision替换为所选模型仓库真实存在的40位提交。基座和processor固定同版本；示意revision会被拒绝。根据3060实测调整图像/上下文预算，保留完整必要信息。默认本地缓存，只有--allow-downloads才允许下载。

先保存同基座基线：

```powershell
python -m training.evaluate --config var/config/smoke.json --package var/datasets/sft/smoke-v2 --split smoke_check --output var/runs/baseline/smoke-v2
```

再执行训练和新进程重载对照：

```powershell
python -m training.finetune --config var/config/smoke.json --package var/datasets/sft/smoke-v2 --output var/runs/sft/smoke-v2-run1
python -m training.evaluate --config var/config/smoke.json --package var/datasets/sft/smoke-v2 --split smoke_check --adapter-run var/runs/sft/smoke-v2-run1 --output var/runs/evaluation/smoke-v2-run1
```

微批固定1，gradient_accumulation累积指定次数后更新，max_steps表示实际优化器更新次数。种子固定样本顺序和模型初始化条件。只对语言层每层self_attn的q_proj/v_proj注入LoRA，视觉模块和连接部分保持冻结；按完整模块路径验证，不能泛用所有名为q_proj的层。[PEFT适配器说明](https://huggingface.co/docs/peft/v0.17.0/en/package_reference/peft_model)

训练对每条样本进行完整模板编码，确认prompt是完整序列的稳定前缀。prompt和padding的labels为-100，目标assistant及结束模板参与监督；不截断超限证据或目标。图文样本必须产生pixel_values，图片数和路径显式校验。冻结视觉模块仍会对图像执行前向计算。

训练检查有限loss、有限且非零LoRA梯度、冻结参数未被优化器修改及适配器权重实际变化。开发loss按有效目标token加权，使用开发分区选择保存点，不使用test选点。当前输出不是可恢复优化器状态的断点；中断后使用新运行目录重新开始，不默认为继续训练。

## 产物与效果判读

训练目录含`run_manifest.json`、`encoding_report.json`、`steps.jsonl`、`adapter/`和`processor/`。记录数据/输入/代码哈希、依赖、真实步数、有效目标长度、开发loss、耗时及CUDA峰值。失败记录为failed或interrupted；输出目录不覆盖。

评测在新进程加载同基座及已校验哈希的适配器，对完全相同的提示、证据、图片和解码参数分别运行adapter off/on。训练家族与检查家族交叉时拒绝执行。逐题结果保存于`inputs.jsonl`、`predictions.jsonl`，汇总于`evaluation.json`。

自动指标包括严格JSON有效率、引用ID合法率、引用集合F1及规范化主张精确匹配。精确匹配不是完整语义评分，同义改写可能不匹配；引用存在也不代表支持结论。正式效果仍按事实、对象/时期/单位、视觉关系和引用支持逐题复核。当前评测范围是“已给定支持证据后的生成”，不报告检索率或整套拒答能力。

训练产物接回工程时只在generate任务启用；共享后端中的plan/assess/verify继续保持各自约定。本轮独立训练入口不改变这些任务的运行方式。
