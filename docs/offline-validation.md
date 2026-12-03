# 离线建库与小模型验证

文件直接进入应用用例，不要求网页或HTTP上传。命令行只负责参数与JSON输出，PDF/图片准备、持久索引、发布和问答均复用正式组件。

```mermaid
flowchart LR
    F[本地PDF / PNG / JPEG] --> I[IngestWorkflow]
    I --> P[规范准备与材料保存]
    P --> E[文字/图像编码与索引]
    E --> B[一致发布]
    B --> Q[QueryWorkflow]
    Q --> A[答案、实际引用与轨迹]
```

## 命令入口

在项目根目录使用已安装项目的Python环境：

```powershell
python -m visionscope doctor
python -m visionscope documents
python -m visionscope status <job_id>
```

doctor只报告依赖版本、CUDA和实际显存，不加载权重或发网络请求。documents与status只读取本地登记/任务，不依赖模型配置。重新可编辑安装后也可以使用visionscope命令。

完整离线环境使用ocr、encoding、indexing、generation可选依赖，例如`python -m pip install -e ".[ocr,encoding,indexing,generation]"`。GPU机器先按[PyTorch官方安装说明](https://pytorch.org/get-started/previous-versions/)选择与驱动兼容的CUDA构建；本项目对应torch 2.9.1与torchvision 0.24.1。仅满足包版本不表示已安装CUDA版本，仍需doctor核对。

生成后端支持local与http。CLI未设置模型环境变量时默认候选为Qwen3-VL-2B-Instruct，适合小模型验证；根目录.env.example示例使用8B，两者需显式选择并匹配processor。local在进程内加载模型，http使用兼容模型服务接口。程序不自动读取.env文件；文件清单、缓存、固定版本和完整环境示例见[环境与模型准备](setup.md)。

```powershell
$env:VISION_MODEL_BACKEND = "local"
$env:VISION_MODEL_NAME = "Qwen/Qwen3-VL-2B-Instruct"
$env:VISION_PROCESSOR_ID = "Qwen/Qwen3-VL-2B-Instruct"
$env:VISION_PROCESSOR_REVISION = "89644892e4d85e24eaac8bacfd4f463576704203"
$env:VISION_DEVICE = "cpu"
$env:VISION_GENERATION_DEVICE = "cuda"
```

上例为2B固定提交。若切换模型，需同步配置其模型身份、processor和实际固定提交；生成模型与processor使用同一版本，BGE/CLIP仍沿用各自固定版本。不要使用示意字符串或把main当作不可变版本。

VISION_DEVICE控制OCR/检索/重排，VISION_GENERATION_DEVICE只控制本地生成。开发GPU显存较小时可将前者留在CPU；两种设备的速度分别记录。运行环境需安装匹配驱动的CUDA版PyTorch，doctor中cuda_available为false时不能据此验证CUDA推理。

## 先检查模型，再检查文件链路

```powershell
python -m visionscope model-check
python -m visionscope model-check --image <本地图片路径>
python -m visionscope ingest <文件路径>
python -m visionscope ask --doc <doc_id> --question "结合报告说明设备特点，并引用依据"
python -m visionscope verify-file <文件路径> --question "结合报告说明设备特点，并引用依据"
```

首次使用时默认只读本地缓存。确认允许下载后，在子命令之前显式加--allow-downloads，例如`python -m visionscope --allow-downloads model-check`。这可能下载完整模型权重；后续命令重新默认仅本地。--model-revision可在本次命令覆盖固定提交，--root指定独立工作区。

model-check执行一次真实JSON模型调用，检查完整模板、可选图片输入、设备、预算与输出格式，报告真实token数及CUDA分配峰值。它只验证接口；资料理解效果由实际文档问答与后续评测检验。

verify-file在同一运行实例中完成建库与问答，输出两部分结果。明确查数题可直接使用工具格式化而无需生成调用；检查生成链路时应增加开放解释或图意题，在trace中确认model.generate/model.verify调用及实际引用。检查execution_status、warnings和各路线状态，明确BM25降级与完整混合检索的区别。退出码0表示用例完成，不表示答案质量已评测。

CLI属于本地工作区操作者入口，按文件系统已有访问权限读取本地登记，--doc仍要求明确选择。现有[HTTP入口](service-api.md)使用单工作区Bearer认证与可信范围，不能把客户端doc_ids当作权限。附图通过`ask --image`登记到本地会话；联网只在显式`--web`时允许，公开检索词可用--public-query指定。

## 任务、复用与更新

IngestWorkflow执行登记→parsing→indexing→publishing→成功，job_id持久保存每次执行的阶段和结果。仅发布事务提交后返回published。规范材料和索引分别校验复用；不存在时执行该阶段，损坏或不一致明确失败。

新建文档返回doc_id/build_id。相同文件作为新逻辑文档导入时可共享资源，但仍有独立来源；同一逻辑文档复用/更新需明确目标：

```powershell
python -m visionscope ingest <文件路径> --target-doc <doc_id> --expected-build <当前active_build_id>
```

预期活动版本用于防止慢任务覆盖较新的版本。发布失败保留旧可查询版本及本次草稿；修正问题后重新运行，创建新任务记录并恢复已保存阶段。解析和索引配置身份包含实际tokenizer、模型空间、分词和准备规则版本，不能用同一构建混存不兼容配置。

每个build只允许一个running准备任务。正常异常记录failed，键盘中断记录interrupted；进程硬退出留下的running任务不在启动时被其他进程自动抢占。先确认原进程已停止，再执行：

```powershell
python -m visionscope interrupt-job <job_id> --confirm-stopped
```

任务日志与活动构建分别管理。发布完成后即使任务终止记录失败，也应通过documents核对活动版本；不要据任务提示擅自回退已发布文档。

## 本地后端

LocalQwenJsonModel与HTTP后端共用JSON任务提示和模型消息构造，使用匹配processor计数；生成前再次检查实际input_ids，禁止截断。生成在inference_mode下确定性执行，检查EOS结束，超限/未结束返回明确错误。所有任务继续共用QueryControl次数、时限与取消状态，CUDA峰值按最大值汇总。

权重首次生成才加载，实例内串行生成以控制峰值；模型加载与第三方算子内部不能承诺立即取消，生成过程中在token边界继续检查截止时间。推理实现参考[官方Qwen3-VL模型说明](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct)。

## 验证范围

离线集成验证覆盖实际自制PDF、原生表格、SQLite材料/索引/发布、文件到带引用500g答案、重复复用、失败恢复、版本冲突、任务互斥及CLI接线。版面/OCR、向量、排名与部分计数使用明确夹具时单独记录，不视为预训练模型质量结果。

本地后端机制以明确CPU张量夹具检查模板、生成参数、无梯度、EOS、用量、超限和取消；实际GPU上的模型检查应在具备所需缓存与CUDA环境的设备执行。本节介绍CLI与文件链路；训练操作见[正式训练](release-training.md)，网页见[Web说明](../frontend/README.md)，不能据本节验证范围推断其他模块未接入或已实测。
