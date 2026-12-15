# 环境与模型准备

本指南说明运行多模态文档智能体所需的依赖、模型文件、环境变量及分级检查。命令在项目根目录执行；Windows 示例使用 PowerShell。API 字段见 [HTTP 服务](service-api.md)，页面操作见 [Web 使用说明](../frontend/README.md)。

## 1. 选择运行方式

| 方式 | 本机需要准备 | 适用条件 |
|---|---|---|
| 本地生成 `local` | Qwen 完整权重及配套 processor 文件；BGE、CLIP、reranker 和 Paddle 模型 | 有足够内存、显存与磁盘的开发或 GPU 机器 |
| HTTP 生成 `http` | 与服务端匹配的 Qwen 预处理文件；本地检索与 Paddle 模型；模型服务地址与凭据 | 生成由独立服务承担，本机仍执行解析、检索与输入预算检查 |

项目提供的是生成服务客户端，`run_web.py` 不会替你启动端口 9000 上的模型服务。HTTP 服务须支持项目实际发送的图文消息与 JSON 任务；兼容接口名称本身不能证明图片、模板、输入预算都兼容。

CPU 可用于解析和小语料检索；本地生成速度与容量需按机器验证。网页默认配置使用 8B，CLI 未设置模型时有 2B 默认值，建议始终显式配置模型身份。不要仅根据参数量推断整条链路的显存需求。

## 2. 安装运行依赖

使用 Python 3.11 独立环境，Node 使用 `^20.19.0 || >=22.12.0` 所兼容版本。网页构建完成后，提供静态页面的服务进程不依赖 Node。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[api,generation,encoding,indexing,ocr]"
cd frontend
npm ci
npm run build
cd ..
```

依赖分组和固定版本以 [pyproject.toml](../pyproject.toml) 为准。上面不安装训练工具链；只使用 CLI 时可省略 `api` 及前端构建。GPU 使用前核对当前环境的 PyTorch CUDA 构建与驱动，安装细节见 [GPU 环境](gpu-training-setup.md)。当前 OCR 分组安装的是 `paddlepaddle`，不能因为 PyTorch 支持 CUDA 就假定 Paddle 也支持 GPU。

## 3. 模型与文件分别由谁加载

`processor` 是代码加载的输入预处理器，内部包括分词、图像预处理与聊天模板。用户准备配套文件并配置模型身份，不需要自行实例化或另外训练 processor。

| 组件 | 当前模型 | 固定 revision | 文件与用途 |
|---|---|---|---|
| 生成与计数默认 | `Qwen/Qwen3-VL-8B-Instruct` | `0c351dd01ed87e9c1b53cbc748cba10e6187ff3b` | 本地生成需权重、配置、tokenizer、图像预处理及模板；HTTP 本机需配套预处理文件 |
| 小模型验证可选 | `Qwen/Qwen3-VL-2B-Instruct` | `89644892e4d85e24eaac8bacfd4f463576704203` | 与 8B 二选一配置，不能混用其 tokenizer 或适配器 |
| 文本向量 | `BAAI/bge-m3` | `5617a9f61b028005a4858fdac845db406aefb181` | 配置、tokenizer 与 PyTorch `.bin` 权重 |
| 图文向量 | `OFA-Sys/chinese-clip-vit-base-patch16` | `36e679e65c2a2fead755ae21162091293ad37834` | 图文配置、tokenizer、图像预处理与 PyTorch `.bin` 权重 |
| 文本重排 | `BAAI/bge-reranker-v2-m3` | `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e` | 配置、tokenizer 与 safetensors 权重 |
| 版面 | `PP-DocLayout-S` | 由已安装 Paddle SDK 获取 | Paddle 推理模型目录 |
| 区域 OCR | `PP-OCRv5_mobile_det`、`PP-OCRv5_mobile_rec` | 由已安装 Paddle SDK 获取 | 检测及识别模型，禁用额外方向/展平模型 |
| 视觉表格结构 | `SLANet_plus` | 由已安装 Paddle SDK 获取 | 表格结构推理模型；文字由区域 OCR 路径提供 |

Hugging Face 模型默认缓存位于 `<工作区>/var/cache/huggingface`，保留 `models--…/snapshots/<revision>` 等 Hub 缓存结构。只把权重散放到 `var` 或只设置系统默认缓存，不等于项目能找到它们。Qwen 身份由环境变量配置；BGE、CLIP、reranker 默认身份定义于 [models.py](../src/visionscope/infrastructure/models.py) 与 [reranker.py](../src/visionscope/infrastructure/reranker.py)，当前没有为这三者提供独立模型路径环境变量。

### 显式下载 Hugging Face 文件

以下示例**执行时会访问网络并下载大文件**，不会随启动检查自动执行。需先完成依赖安装，在项目根目录通过同一个虚拟环境运行。示例下载 8B 本地生成所需文件，以及三种检索模型文件；2B 验证时替换 `qwen_id` 与 `qwen_revision`。

```powershell
@'
from pathlib import Path
from huggingface_hub import snapshot_download
from visionscope.infrastructure.models import BGE_MODEL, BGE_REVISION, CLIP_MODEL, CLIP_REVISION
from visionscope.infrastructure.reranker import RERANK_MODEL, RERANK_REVISION

cache = Path("var/cache/huggingface").resolve()
qwen_id = "Qwen/Qwen3-VL-8B-Instruct"
qwen_revision = "0c351dd01ed87e9c1b53cbc748cba10e6187ff3b"
metadata = ["*.json", "*.txt", "*.model", "*.jinja"]
models = [
    (qwen_id, qwen_revision, metadata + ["*.safetensors"]),
    (BGE_MODEL, BGE_REVISION, metadata + ["pytorch_model*.bin"]),
    (CLIP_MODEL, CLIP_REVISION, metadata + ["pytorch_model*.bin"]),
    (RERANK_MODEL, RERANK_REVISION, metadata + ["*.safetensors"]),
]
for model_id, revision, patterns in models:
    path = snapshot_download(model_id, revision=revision, cache_dir=cache,
                             allow_patterns=patterns, token=False)
    print(model_id, path)
'@ | .\.venv\Scripts\python.exe -
```

HTTP 模式本机可将 Qwen 对应项的 patterns 改为 `metadata`，省去本机生成权重；独立模型服务仍须自行准备权重。准备完成后保持 `VISION_LOCAL_FILES_ONLY=true`，防止项目在调用时尝试补下载。若设为 `false`，Qwen 快照解析也允许下载权重，不能将其理解为“仅自动获取 processor”。

离线搬运应保留缓存结构及其引用的实际文件；有些系统用符号链接指向 `blobs`，只拷贝 snapshot 目录可能留下失效链接。下载脚本完成仅表示缓存准备，最终通过后面的真实模型和建库检查确认可用。

### Paddle 文件准备

在首次加载 Paddle 前设置缓存与模型源：

```powershell
$env:PADDLE_PDX_CACHE_HOME = Join-Path $PWD 'var/cache/paddlex'
$env:PADDLE_PDX_MODEL_SOURCE = 'BOS'
```

当前装配按模型名懒加载，SDK 在首次相关任务中获取文件。可先在联网的同版本环境完成代表性原生页、扫描页与表格页建库，再搬运完整 Paddle 缓存到目标机器相同配置目录，逐类验证离线加载。开启 `VISION_LOCAL_FILES_ONLY=true` 时，运行时装配（`build_runtime`）会自动设置 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True` 并默认将 `PADDLE_PDX_CACHE_HOME` 指向 `VISION_DATA_DIR/cache/paddlex`，以跳过 PaddleX 模型源连通性检查；但完全离线机器仍应在断网条件下实际验证模型缓存，不能只检查环境变量。

底层版面适配器支持 `model_dir` 参数，但当前 `build_runtime` 未将它暴露为环境变量；区域 OCR 和表格读取器也未提供统一的自定义目录配置入口。需要自定义装配时修改适配配置，不能凭空添加一个环境变量并假定生效。当前固定的是 SDK 版本与模型名，尚未像 Hugging Face 模型一样记录逐模型固定提交和文件清单。

## 4. 配置进程环境

[.env.example](../.env.example) 是字段模板，程序不会自动读取 `.env` 文件。下面配置仅对当前 PowerShell 及其启动的进程生效；PyCharm 请填入对应运行配置。

```powershell
$env:VISION_ROOT = (Get-Location).Path
$env:VISION_MODEL_BACKEND = 'local'
$env:VISION_MODEL_NAME = 'Qwen/Qwen3-VL-8B-Instruct'
$env:VISION_PROCESSOR_ID = 'Qwen/Qwen3-VL-8B-Instruct'
$env:VISION_PROCESSOR_REVISION = '0c351dd01ed87e9c1b53cbc748cba10e6187ff3b'
$env:VISION_LOCAL_FILES_ONLY = 'true'
$env:VISION_DEVICE = 'cpu'
$env:VISION_GENERATION_DEVICE = 'cuda'
$env:VISION_API_TOKEN = (& .\.venv\Scripts\python.exe -c 'import secrets; print(secrets.token_urlsafe(32))')
```

网页“连接工作区”输入同一个 `VISION_API_TOKEN`；在本机查看并自行保存，勿写入公开配置或截图。切换 HTTP 生成时，再设置：

```powershell
$env:VISION_MODEL_BACKEND = 'http'
$env:VISION_MODEL_BASE_URL = 'http://127.0.0.1:9000/v1'
# VISION_MODEL_NAME 填写服务端实际接受的模型名；processor 对应实际权重和预处理版本。
# 如供应商要求，设置 VISION_MODEL_API_KEY；显式联网搜索使用 TAVILY_API_KEY。
```

| 配置 | 含义及注意事项 |
|---|---|
| `VISION_ROOT` | 持久工作区根；网页启动器使用自身所在项目目录，CLI 可通过 `--root` 显式指定 |
| `VISION_MODEL_BACKEND` | `local` 或 `http`；请显式设置，不依赖不同入口的默认值 |
| `VISION_MODEL_NAME` | 本地为受支持 Qwen 模型身份；HTTP 为服务接受的模型名或别名 |
| `VISION_PROCESSOR_ID` / `VISION_PROCESSOR_REVISION` | 本地固定 Qwen3-VL 预处理文件身份与 40 位提交；需与实际生成模型、模板及图像配置匹配 |
| `VISION_MODEL_BASE_URL` / `VISION_MODEL_API_KEY` | 仅 HTTP 生成服务地址及其凭据；与网页工作区令牌不同 |
| `VISION_DEVICE` | 检索向量、重排与 OCR 的设备配置；默认 CPU，PyTorch/Paddle 设备支持须分别核对 |
| `VISION_GENERATION_DEVICE` | 仅本地生成的 `cpu`/`cuda`；HTTP 服务器的设备不由它控制 |
| `VISION_LOCAL_FILES_ONLY` | `true`/`false`；API 装配沿用该值，CLI 每次根据 `--allow-downloads` 显式选择 |
| `VISION_API_TOKEN` | 单工作区 API Bearer 令牌，至少 24 字符 |
| `TAVILY_API_KEY` | 联网搜索供应商凭据；默认本地资料模式无需填写 |
| `VISION_ADAPTER_RUN` | 可选的完整已完成训练运行目录，内含 manifest 与 adapter；仅本地生成支持，不是直接填 adapter 子目录 |

模型名相同不足以保证兼容。HTTP 服务的权重版本、聊天模板、图像处理和实际长度策略须与本地计数器一致。更换嵌入模型或预处理身份后应为文档建立匹配的新构建，旧空间向量不可混用。

## 5. 按层验证

```powershell
.\.venv\Scripts\python.exe -m visionscope doctor
.\.venv\Scripts\python.exe run_web.py --check
.\.venv\Scripts\python.exe -m visionscope model-check
.\.venv\Scripts\python.exe -m visionscope model-check --image 'path/to/image.png'
.\.venv\Scripts\python.exe -m visionscope ingest 'path/to/document.pdf'
.\.venv\Scripts\python.exe -m visionscope documents
.\.venv\Scripts\python.exe -m visionscope ask --doc '<实际doc_id>' --question '结合资料说明主要内容，并引用依据'
.\.venv\Scripts\python.exe run_web.py
```

替换示例文件和实际文档 ID，再执行相应命令。检查的含义不同：

1. `doctor`：依赖、CUDA 与设备信息；不加载权重、不发请求。
2. `run_web.py --check`：前端构建、令牌、运行配置与启动依赖；不装配完整运行时，不验证缓存或模型质量。
3. `model-check`：执行一次真实 JSON 模型调用；附图版本再检查图文输入。不等于检索或文档理解评测。
4. `ingest` + `ask`：检查真实文件到持久知识、检索、回答与引用；原生页、扫描页、表格页要分别覆盖。确定性表格答案可能绕过生成，验证生成还应检查开放问题对应的实际调用轨迹。
5. 浏览器打开 `http://127.0.0.1:8000`，连接、上传、提问并查看来源；`GET /health` 只表示服务存活。

CLI 全局选项放在子命令之前，例如 `python -m visionscope --root . --allow-downloads model-check`；该命令显式允许下载，下一条 CLI 命令恢复默认仅本地。上面列出的是操作步骤，未将它们作为本次文档更新中新机器或真实模型验证的结果。常见失败见[故障排查](troubleshooting.md)。
