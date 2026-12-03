# PyCharm直接运行训练

打开完整VisionScope工程，选择已经安装好依赖的项目Python解释器。模型仍由操作人员手动下载；该训练入口不会下载模型、安装依赖或访问模型仓库。

## 操作

1. 手动准备完整模型缓存及标准数据包。
2. 打开项目根目录run_training.py。
3. 根据所用电脑/数据，修改顶部PROFILE和EXPERIMENT_NAME。
4. 右键文件 → 运行run_training。运行参数留空，无需切换终端输入命令；脚本自动定位项目根目录。
5. 等待控制台的五个阶段完成，打开提示的dev/test两份answers.md查看原模型/微调模型回答；回传控制台提示的整个实验目录。

| 设置 | 含义 |
|---|---|
| PROFILE='formal' | var/config/formal.json、data/sft数据、8B候选及RTX PRO 5000检查 |
| EXPERIMENT_NAME='run1' | 实验名称；新方案使用run2等新名称 |
| RUN_PROBE=True | 先运行两步短跑；同实验有匹配成功记录时复用 |
| TRAINING_EPOCHS=2.0 | 按实际训练样本数计算两轮对应的优化器步数；当前为950步 |
| EVALUATE_TEST=True | 训练完成后自动比较开发集和最终测试集；测试集不参与选点 |

当前发布版使用formal配置和data/sft固定数据。若配置文件不存在，入口从已固定提交的对应模板生成；若已存在则沿用。其中max_steps由根脚本按`ceil(样本数 × 轮数 / 梯度累积)`重新计算，因此已有本地配置中的300步也会被本次950步预算替代，其他超参数保持不变。实际生效配置存入实验目录config.json，样本数、目标轮数、实际步数及取样次数记入experiment.json。

## 模型手动存放

下载文件保持Hub缓存结构：

```text
var/cache/huggingface/
  models--Qwen--Qwen3-VL-8B-Instruct/
    snapshots/<formal.json中的revision>/
      config.json
      tokenizer及processor文件
      聊天模板
      model.safetensors或权重索引及全部分片
```

缓存目录可通过配置文件cache_dir指定，但文件必须匹配model_id和revision。不要只复制某一权重分片，或将不同版本的processor混用。

脚本会设置进程级离线选项并验证本地快照。缺模型时停止并说明原因，不自动下载；需要下载时手动完成后再次点击。训练前解释器及依赖环境仍需一次性准备，之后无需每轮重复安装。目标电脑需同步本版完整工程，不能仅复制根脚本而遗漏training/experiment.py及其依赖模块。

## 执行顺序

数据/配置核对 → 本地模型与硬件检查 → 可选两步短跑 → 正式训练 → 重载适配器并进行base/adapter配对评测。formal使用data/sft中的全部2632条冻结案例，已移除未修复记录。准入方式为实际模型辅助与程序筛查，独立人工金标升级不作为本轮开训前置。

入口核对基础任务覆盖、manifest中的sft_training_ready和当前package_hash，防止修改数据后沿用旧验收。完整系统E2E与独立固定证据SFT分开运行，前者的待执行项目不阻塞后者。

控制台按阶段显示进度，训练时逐步打印loss；完整配置与中间产物留在var。GPU模型在阶段之间回收，训练和评测顺序执行，不同时启动多个模型阶段。

## 产物与再次运行

```text
var/runs/experiments/formal-run1/
  experiment.json        当前阶段、状态及报告位置
  data-audit.json
  config.json
  hardware-1/            实际环境及GPU原生算子检查
  probe/                 可选两步训练
  training/              最佳LoRA、processor、检查点和日志
  evaluation-1/dev/      原始输入、回答、评分和answers.md
  evaluation-1/test/     当前默认开启的最终测试对照
  error.txt              失败时的完整错误
```

同一实验再次点击：完成且配置/代码/数据/实际输入一致的训练直接复用；中断且有有效检查点时恢复，底层核对环境及身份；无检查点或身份变化时要求新实验名，不覆盖旧目录。重新评测使用新的evaluation-N目录。

当前默认在训练后执行最终测试。训练过程按开发集损失选择最佳适配器，测试集仅作最后评测；后续日常调参将EVALUATE_TEST设为False，使用dev。不要在已运行实验期间编辑训练代码或配置。实际训练与评测逻辑仍由现有模块负责，命令行入口继续保留用于批量实验。
