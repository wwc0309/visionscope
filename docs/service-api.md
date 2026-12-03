# HTTP服务入口

API复用正式建库、查询与来源组件，面向一个受信工作区。配置来自环境变量，所有API请求使用同一工作区Bearer令牌；适合单工作区部署。[网页开发入口](../frontend/README.md)已接入文档列表、运行时鉴权、同步上传、查询附图与问答，并支持实际引用的整页／区域预览、缩放与位置高亮。

首次运行先按[环境与模型准备](setup.md)准备权重、预处理文件与进程环境；失败时参阅[故障排查](troubleshooting.md)。下列命令只启动API，不替代模型准备。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[api,generation,encoding,indexing,ocr]"
$env:VISION_ROOT=(Get-Location).Path
$env:VISION_API_TOKEN=(.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
.\.venv\Scripts\python.exe -m uvicorn visionscope.api.server:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

模型与processor环境见.env.example；其文件内容不自动加载。启用SFT时设置VISION_ADAPTER_RUN为完整训练目录。HTTP推理服务后端自行管理适配器，不能与本地适配器路径混用。

## 网页与API同源运行

先在frontend目录执行npm ci和npm run build。依赖、模型及上述进程环境准备好后，可在PyCharm使用项目Python解释器运行根目录run_web.py，或在工程根目录执行：

```powershell
.\.venv\Scripts\python.exe run_web.py --check
.\.venv\Scripts\python.exe run_web.py
```

--check只验证前端构建、令牌和模型／processor配置是否具备，不装配Runtime、不加载权重或验证模型效果。默认启动地址为http://127.0.0.1:8000；页面与/api共用一个进程。点击“连接工作区”时输入该进程VISION_API_TOKEN对应令牌。配置可在PyCharm运行配置的环境变量中填写，.env.example提供字段示例。

API在frontend/dist/index.html存在时挂载固定静态构建目录；无构建时保留纯API行为。路由优先处理/health和/api，未知接口或静态资源返回404，不回退到网页。模型服务采用HTTP后端时使用独立端口／地址，例如http://127.0.0.1:9000/v1。公网部署时再配置TLS与反向代理。

| 接口 | 输入 | 输出 |
|---|---|---|
| GET /health | 无 | 进程存活状态，不加载模型做推理 |
| GET /api/documents | Bearer | 已登记文档、活动构建 |
| POST /api/upload | multipart file，可选target_doc_id/expected_active_build_id | 同步建库及发布结果 |
| GET /api/jobs/{job_id} | 实际任务ID | 保存的任务状态 |
| POST /api/images | multipart file | 临时查询图片image_id |
| POST /api/query | question、doc_ids、image_id、source_mode、public_queries | AnswerResponse或技术错误 |
| GET /api/queries/{query_id}/references/{evidence_id}/{source_index} | 回答中实际引用，可选view=source/page | 已授权页/区域图或公开网页URL |

请求头Authorization: Bearer <令牌>。上传支持PDF、PNG、JPEG，由正式接收层校验真实媒体；单文件最大100MB，POST需要Content-Length。服务串行执行重任务，忙时返回429。更新文档显式校验预期旧构建，避免覆盖错误版本。

来源接口的source_index从0开始，定位该evidence_id实际返回的sources列表。view默认source，保持区域优先、没有区域时返回整页的既有行为；view=page返回该引用所属的整页PNG。两种视图均检查已保存回答中的实际引用、固定快照、当前工作区权限与页／区域身份，不接受任意页码或文件路径。附图仍检查所有者和有效期；网页返回规范公开URL，视图参数不改变其目标。

图片响应带X-VisionScope-Source-View（page或source）及Cache-Control: private, no-store。文档bbox_norm相对于显示整页，前端只在确认page响应的整页图上按比例高亮；区域截图不直接套用整页坐标。网页URL通过来源接口再次解析后可打开，不将外站HTML嵌入页面。此接口支持已引用页面的查看，不提供整份PDF任意翻页。

单进程持有模型实例，不使用reload或多个worker复制显存。对外部署由反向代理处理TLS和请求体限制。内部轨迹保存在var/queries；公开响应不返回文件路径或完整内部调用日志。多租户账号与组织权限不在单工作区接口中暗示已实现。
