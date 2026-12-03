# 从仓库开始训练

仓库包含训练代码、固定配置和完整的 `data/sft` 数据包。目标环境为Python 3.11及RTX PRO 5000 Blackwell。模型手动下载，训练入口离线读取。

## 1. 拉取与创建环境

PyCharm选择“从版本控制获取”，地址：`https://github.com/wwc0309/visionscope.git`。已有工程更新当前分支。打开包含pyproject.toml、run_training.py、data的根目录。

在“设置 → 项目 → Python解释器 → 添加本地解释器”中，以Python 3.11创建项目 `.venv`。以下命令在PyCharm底部终端执行，当前目录为工程根目录：

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install torch==2.9.1 torchvision==0.24.1 --index-url https://download.pytorch.org/whl/cu128
.\.venv\Scripts\python.exe -m pip install -e ".[generation,training]"
.\.venv\Scripts\python.exe -m pip check
```

独立SFT仅安装生成与训练依赖。版本配对依据[PyTorch官方版本表](https://pytorch.org/get-started/previous-versions/)，GPU驱动和原生前反向算子在启动时实际检查。

## 2. 手动准备模型

下载[Qwen3-VL-8B-Instruct固定版本](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct/tree/0c351dd01ed87e9c1b53cbc748cba10e6187ff3b)的完整文件，放入：

```text
var/cache/huggingface/models--Qwen--Qwen3-VL-8B-Instruct/
  snapshots/0c351dd01ed87e9c1b53cbc748cba10e6187ff3b/
    config.json
    generation_config.json
    tokenizer.json
    tokenizer_config.json
    preprocessor_config.json
    chat_template.json 或 chat_template.jinja
    model.safetensors.index.json
    所有权重分片及该版本其余配套文件
```

已有相同版本缓存可直接复用。权重、processor、tokenizer使用同一提交。训练数据已随Git提供。

## 3. 右键运行

打开根目录run_training.py，保持：

```python
PROFILE = 'formal'
EXPERIMENT_NAME = 'run1'
RUN_PROBE = True
TRAINING_EPOCHS = 2.0
EVALUATE_TEST = True
```

右键“运行”，参数留空。脚本自动初始化var/config/formal.json，依次核对冻结数据、本地模型、GPU环境，进行两步短跑，随后自动执行正式训练，以及开发集、测试集的base/adapter对照。

训练预算由通过准入的训练样本数计算：`ceil(训练样本数 × TRAINING_EPOCHS / 梯度累积)`。当前1899条、2轮、梯度累积4、微批1，对应950个优化器步骤，实际取样3800次。根脚本计算的步数覆盖本地配置中的旧max_steps；其他配置沿用var/config/formal.json，生效配置和样本预算分别保存到实验目录的config.json和experiment.json。直接使用命令行训练时，模板max_steps也已同步为950。

语言层q/v LoRA，rank=8、alpha=16；最大长度4096，输出预留768，每例至多2图。assess/generate混合监督，视觉编码器和基座冻结。两轮是本次初始预算，最终返回开发集损失最低的适配器。

训练1899条、开发370条、测试363条，按来源家族固定分区。dev用于选点，test在训练完成后评测，不参与梯度更新或最佳检查点选择。当前已启用最终测试；后续调参实验可设EVALUATE_TEST=False，仅使用dev。调整方案时修改本地配置或TRAINING_EPOCHS并更换实验名，保留旧结果。

## 4. 产物与恢复

产物目录为 `var/runs/experiments/formal-run1/`，包含：

- experiment.json、data-audit.json、config.json；
- hardware-1：实际显卡/驱动/原生算子记录；
- probe：两步短跑；
- training：run_manifest.json、steps.jsonl、最佳adapter、processor及checkpoints；
- evaluation-1/dev与evaluation-1/test：各自包含evaluation.json、inputs.jsonl、predictions.jsonl、answers.md。

控制台完成时会打印实验根目录及dev/test可读报告的绝对路径。回传整个实验目录即可复核。文件较大时至少保留上述配置、hardware、训练清单/日志/最佳adapter与processor及全部评测文件；基座不需要回传。

再次运行会复用身份一致的成功阶段，或恢复已提交检查点。数据、代码或配置改变时使用新实验名。模型缓存、检查点、运行输出和本地环境保持在Git之外。

[指标定义](evaluation.md) · [回答与训练分工](answering-training-contract.md)
