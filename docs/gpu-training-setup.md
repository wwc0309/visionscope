# 目标电脑：3060小批训练验证

适用于Windows/PyCharm或PowerShell、RTX 3060 12GB、Python 3.11。含模型准备入口的固定代码版本为`training-prep-2026-12-01.1`。先运行已验收smoke-v2的21条训练、10条开发、10条检查案例，其中训练图像案例14条。

本阶段仅验证独立生成侧；不需要安装OCR、建立检索索引或启动网页。完整数据与权重通过本地目录传输，代码从Git获取。

## 1. 获取固定代码版本

先确认目标机器可运行`git --version`、`py -3.11 --version`和`nvidia-smi`。后者应显示目标显卡及驱动信息。以下PyTorch命令使用CUDA 12.6构建，应先确认驱动支持该运行时；不满足时先更新兼容驱动。

首次下载：

```powershell
Set-Location ([Environment]::GetFolderPath('Desktop'))
git clone --branch training-prep-2026-12-01.1 https://github.com/wwc0309/visionscope.git visionscope-training
Set-Location .\visionscope-training
git rev-parse HEAD
```

按标签克隆会固定到该提交。所有后续命令均在这个项目根目录执行。

## 2. 新建环境并检查CUDA

目标电脑单独建立虚拟环境。下面直接调用其Python，无需激活脚本：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install torch==2.9.1 torchvision==0.24.1 --index-url https://download.pytorch.org/whl/cu126
.\.venv\Scripts\python.exe -m pip install -e ".[generation,training]"
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m visionscope doctor
```

torch/torchvision组合与CUDA源见[PyTorch官方安装表](https://pytorch.org/get-started/previous-versions/#v291)。若普通PyPI连接不稳定，非PyTorch依赖可使用可靠镜像；CUDA版torch仍使用上面的对应源。

doctor应显示cuda_available=true、目标显卡和实际空闲显存。OCR/jieba等未安装不影响独立SFT。首次验证前确认GPU空闲，保留doctor输出；不能把CPU运行结果当GPU验证。

## 3. 传输并核验数据包

将另行提供的`smoke-v2-training-data.zip`复制到项目根目录。Git不包含var内的数据。核验压缩包哈希后解压：

```powershell
Get-FileHash .\smoke-v2-training-data.zip -Algorithm SHA256
Expand-Archive -LiteralPath .\smoke-v2-training-data.zip -DestinationPath .
.\.venv\Scripts\python.exe -m training.data var/datasets/sft/smoke-v2
```

本次数据压缩包SHA-256：

```text
dc6b1dec15399c681e7ee4f50d103123922715b82bf4a49f6b70a966a7e0ea02
```

解压后应存在`var/datasets/sft/smoke-v2/cases/`、`assets.jsonl`和实际图片。校验命令应读到84个案例、48个资产；训练准入会另外筛选21条，不把全部84条送入训练。

如需导出可检查的训练消息，在目标电脑重新生成，以使用正确的本地图像路径：

```powershell
.\.venv\Scripts\python.exe -m training.data var/datasets/sft/smoke-v2 --split smoke_train --training --output var/datasets/processed/smoke-v2/train.jsonl
```

应显示records=21、images=14。导出文件已存在时换新的输出文件名；实际训练直接读取canonical数据包。

## 4. 固定模型版本、下载权重并生成配置

在PyCharm中可直接运行`training/prepare.py`，也可创建Python运行配置：

| 设置 | 内容 |
|---|---|
| 名称 | 下载验证模型 |
| 目标类型 | Module name／模块名 |
| 模块名 | training.prepare |
| 参数 | 留空 |
| 解释器 | 目标电脑项目的.venv解释器 |
| 工作目录 | 包含pyproject.toml的项目根目录 |

点击Run后，程序会固定模型提交、下载并检查权重/tokenizer/图像处理与聊天模板文件，最后生成`var/config/smoke.json`与`probe.json`。看到`Model preparation completed.`表示准备完成。再次运行沿用已有提交和缓存，并保留已有probe参数。下载步骤不加载GPU模型或启动训练。

已有旧标签版本的项目，可先在PyCharm切换到main并Pull，再使用此入口；原训练准备标签保持不变。以下PowerShell方式仍可用于相同准备过程，选择一种即可。

以下脚本首次从官方Hub查询真实40位提交，先保存配置，再下载该提交的权重与processor。后续重跑沿用已经保存的提交，不追随main更新。此步骤需要访问Hugging Face及模型文件下载域名。

```powershell
@'
import json
from pathlib import Path
from huggingface_hub import HfApi, snapshot_download
from training.runtime import RunConfig

path = Path("var/config/smoke.json")
path.parent.mkdir(parents=True, exist_ok=True)
if path.exists():
    config = json.loads(path.read_text(encoding="utf-8"))
else:
    config = json.loads(Path("training/configs/smoke.example.json").read_text(encoding="utf-8"))
    config["revision"] = HfApi().model_info(config["model_id"]).sha
    RunConfig(**config)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
RunConfig(**config)
print("Pinned model:", config["model_id"], config["revision"])
snapshot_download(
    config["model_id"], revision=config["revision"],
    cache_dir=config["cache_dir"], max_workers=4,
    allow_patterns=["*.json", "*.safetensors", "*.txt", "*.jinja", "*.model"],
)
probe = dict(config, max_steps=2, eval_steps=1, gradient_accumulation=1)
Path("var/config/probe.json").write_text(json.dumps(probe, ensure_ascii=False, indent=2), encoding="utf-8")
print("Prepared var/config/smoke.json and var/config/probe.json")
'@ | .\.venv\Scripts\python.exe -
```

下载方式和固定revision见[Hub官方说明](https://huggingface.co/docs/huggingface_hub/guides/download)。该步骤会下载真实模型文件。无网络的机器可传入完整且同提交的Hub缓存，路径与配置保持一致；不能只复制safetensors而遗漏processor、tokenizer、配置和索引文件。

后续训练/评测默认只读取本地缓存，下载未完整成功时先解决缓存缺失，不改成随机初始化。

## 5. 首次真实模型调用

```powershell
$env:VISION_MODEL_BACKEND = "local"
$env:VISION_MODEL_NAME = "Qwen/Qwen3-VL-2B-Instruct"
$env:VISION_PROCESSOR_ID = $env:VISION_MODEL_NAME
$env:VISION_PROCESSOR_REVISION = (Get-Content var/config/probe.json -Raw | ConvertFrom-Json).revision
$env:VISION_GENERATION_DEVICE = "cuda"
.\.venv\Scripts\python.exe -m visionscope model-check
```

这一步检查模型实际加载、CUDA推理与JSON接口。训练入口使用自己配置中的图像预算；完整问答服务的像素配置另行核对。固定证据评测将继续检查真实图片输入。

## 6. 先保存基线，再做两步SFT和重载对照

以下输出目录首次运行必须不存在；重跑用run2等新目录，保留此前日志。

```powershell
.\.venv\Scripts\python.exe -m training.evaluate --config var/config/probe.json --package var/datasets/sft/smoke-v2 --split smoke_check --output var/runs/baseline/probe-run1

.\.venv\Scripts\python.exe -m training.finetune --config var/config/probe.json --package var/datasets/sft/smoke-v2 --output var/runs/sft/probe-run1

.\.venv\Scripts\python.exe -m training.evaluate --config var/config/probe.json --package var/datasets/sft/smoke-v2 --split smoke_check --adapter-run var/runs/sft/probe-run1 --output var/runs/evaluation/probe-run1
```

两步是优化器更新两次，用于检查实际图文编码、loss、梯度、保存及新进程重载。两步后不以答案是否立即改善作为机制成功标准。评测和训练必须使用同一个probe.json，适配器入口会检查完整配置一致性。

## 7. 通过后进行20步小批试验

两步检查通过后，使用smoke.json的新运行目录：

```powershell
.\.venv\Scripts\python.exe -m training.finetune --config var/config/smoke.json --package var/datasets/sft/smoke-v2 --output var/runs/sft/smoke-run1
.\.venv\Scripts\python.exe -m training.evaluate --config var/config/smoke.json --package var/datasets/sft/smoke-v2 --split smoke_check --adapter-run var/runs/sft/smoke-run1 --output var/runs/evaluation/smoke-run1
```

smoke_check用于这轮机制检查，不作为正式模型最终测试集。正式数据的独立测试审核与规模扩展另行推进。

## 8. 查看与保存结果

重点检查：

- `var/runs/sft/probe-run1/run_manifest.json`：status为completed，冻结检查、LoRA实际更新、真实峰值显存和耗时。
- `encoding_report.json`：真实模型processor计数、有效目标与图片数量。
- `steps.jsonl`：实际训练loss、梯度范数和开发loss。
- `adapter/`：适配器配置与权重；重载需要同一基座。
- `var/runs/evaluation/probe-run1/evaluation.json`与`predictions.jsonl`：基座/适配器逐题配对结果，结合证据复核答案。

如果遇到显存不足、输入超预算或缺图，保留对应报错及run_manifest。优先查看哪一项资源超限，再调整配置并采用新运行目录；改变图像预算后应复核可读性，不删除必要证据来保持原标签。变更训练配置后重新训练相应适配器，不能使用旧适配器冒充同配置对照。

Linux机器沿用相同Python命令与流程；虚拟环境创建改为`python3.11 -m venv .venv`、Python路径改为`.venv/bin/python`，PowerShell脚本相应改为shell或独立Python文件。
