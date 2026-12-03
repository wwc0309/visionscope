# VisionScope Web

环境、模型文件与processor配置见[准备指南](../docs/setup.md)；错误定位见[故障排查](../docs/troubleshooting.md)，完整资料见[文档导航](../docs/README.md)。

面向单可信工作区的文档问答界面。使用 React、TypeScript 和 Vite，与现有 FastAPI 共用文档身份和响应契约。

## 本地演示

前端构建一次后，页面与API可由同一个Python进程提供。先在本目录执行npm ci和npm run build；Node版本要求见下文。按[HTTP服务说明](../docs/service-api.md)准备Python依赖、手动模型与运行环境，再回到工程根目录执行：

```powershell
.\.venv\Scripts\python.exe run_web.py --check
.\.venv\Scripts\python.exe run_web.py
```

也可在PyCharm中使用项目Python解释器右键运行run_web.py，并在运行配置中填写环境变量。打开http://127.0.0.1:8000，点击“连接工作区”，输入本进程工作区令牌。--check检查配置，不加载模型；服务实际可用性仍需通过上传和问答确认。构建后运行页面无需另开Node服务。

## 本地开发

需要 Node.js 20.19+（20.x）或 22.12+；建议使用 Node.js 24 LTS。依赖版本记录在 package-lock.json。

在本目录执行：

```powershell
npm ci
npm run dev
```

打开终端显示的本地地址，默认 http://127.0.0.1:5173。开发服务器只监听本机，端口占用时直接报错。

后端按 [HTTP 服务说明](../docs/service-api.md) 单独准备并启动。默认代理目标为 http://127.0.0.1:8000；需要其他目标时，将本目录 .env.example 复制为 .env.local，修改 VISION_API_TARGET 并重启开发服务器。该变量只配置开发代理，不包含工作区令牌。

点击“连接工作区”，输入后端 VISION_API_TOKEN 对应的令牌。凭据仅保留于当前页面内存，通过 Authorization 请求头发送；刷新、断开或连接失败后重新连接。不要把令牌写入 VITE_* 变量、URL、源码或版本库。开发代理应只指向受信服务。

## 当前范围

- 三栏布局：文档库、问答区和证据预览；窄窗口可打开或收起证据预览。
- 通过 GET /api/documents 读取真实登记文档，支持按名称筛选。
- 仅 active_build_id 非空的文档可勾选；尚未发布的记录不推断为正在处理或失败。
- 明确区分未连接、加载中、空库、无匹配、鉴权失败和服务不可达。
- 上传PDF/PNG/JPEG并同步等待建库发布，单文件最大100MB；成功后刷新并选中新文档。更新既有文档的版本操作尚未在界面开放。
- 提交当前问题（1—4000字符）和显式文档范围；可添加一张最大10MB的PNG/JPEG查询附图。附图先通过/api/images登记，再以image_id提交查询，不进入长期文档库。
- 联网默认关闭，可显式开启；允许联网时可不选本地文档。公开搜索使用当前问题，不自动提交会话历史。
- 回答直接展示公开answer文本及实际来源，区分材料不足、部分回答、冲突、不确定和技术失败；保留缺项与服务受限提示。仅实际返回的证据标记转为可点击引用，未知标记保持原文。
- 点击正文引用或来源卡片可查看授权整页／区域PNG、会话附图及网页出处。文档整页上按bbox_norm高亮，支持50%—300%缩放、适合宽度、显示／隐藏高亮和重新定位；区域截图保留独立视图，不套用整页坐标。
- 同一证据的多个sources分别按source_index选择。切换引用取消旧请求并释放Object URL，失败时清除旧图片并提供重新加载。窄屏自动打开预览栏，关闭或Escape返回来源按钮。
- 消息仅在当前页面内存中保留；每次查询独立发送当前问题。断开、重新连接或鉴权过期清除当前记录、附图和文档选择。
- 新建对话清空问答记录、未发送问题、查询附图和证据预览，保留工作区连接、文档列表及勾选范围，并关闭联网。重任务执行期间暂不可新建。
- 复制回答会同时复制公开回答和实际来源名称／页码／网页地址，保留证据ID供匹配；复制失败时提供手动复制提示。
- 重任务期间禁止重复提交；不显示虚构百分比或流式回答。等待超时或断开不代表同步后端任务已经停止，结果未确认时先刷新检查，不自动重试上传。

## 代码入口

| 文件 | 职责 |
|---|---|
| src/App.tsx | 三栏组合、连接窗口和证据面板显示 |
| src/api/client.ts | HTTP 认证、响应校验、超时及可公开错误信息 |
| src/api/contracts.ts | 文档、建库、问题与公开回答的前端字段契约 |
| src/hooks/useWorkspace.ts | 连接状态、单任务互斥、上传／附图／查询接线与会话清理 |
| src/hooks/useReferencePreview.ts | 预览身份、视图切换、请求取消与图片URL生命周期 |
| src/components/DocumentLibrary.tsx | 文档上传、筛选、发布状态和勾选 |
| src/components/ChatPanel.tsx | 当前问题、附图预览、联网模式与页面内问答记录 |
| src/components/AnswerCard.tsx | 可读回答、业务状态、缺项／冲突与实际来源 |
| src/components/CopyAnswerButton.tsx | 用户触发的回答与来源复制、成功／失败反馈 |
| src/components/EvidencePanel.tsx | 整页／区域／附图及网页出处预览、缩放与坐标高亮 |
| src/components/ConnectionDialog.tsx | 运行时凭据输入、键盘可访问的连接窗口 |
| src/styles.css | 视觉变量、布局和响应式样式 |

## 验证与构建

```powershell
npm run check
npm run build
```

构建产物位于 dist，不纳入版本库。开发代理等待上限660秒，覆盖同步建库；客户端文档列表等待12秒、上传建库600秒、附图登记60秒、查询150秒，引用预览20秒。FastAPI从frontend/dist提供构建页面，开发时可使用Vite代理。公网托管另行配置；npm run preview仅用于检查构建页面。

引用预览通过Bearer认证的GET请求读取二进制资源，凭据不写入img.src。整页高亮要求后端返回X-VisionScope-Source-View: page，部署本批源码后应重启API；旧后端未确认整页视图时，界面给出更新提示并停止绘制高亮。图片只保留于内存，不写入浏览器持久存储。

完整业务演示需要后端模型、解析和检索依赖均可用；页面连接文档列表成功仅表示该接口认证与读取通过。
