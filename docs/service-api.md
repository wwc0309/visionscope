# HTTP服务入口

API复用正式建库、查询与来源组件，面向一个受信工作区。配置来自环境变量，所有API请求使用同一工作区Bearer令牌；适合单工作区部署。网页界面后续通过该接口接入。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[api,generation,training,encoding,indexing,ocr]"
$env:VISION_ROOT=(Get-Location).Path
$env:VISION_API_TOKEN=(.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
.\.venv\Scripts\python.exe -m uvicorn visionscope.api.server:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

模型与processor环境见.env.example；其文件内容不自动加载。启用SFT时设置VISION_ADAPTER_RUN为完整训练目录。HTTP推理服务后端自行管理适配器，不能与本地适配器路径混用。

| 接口 | 输入 | 输出 |
|---|---|---|
| GET /health | 无 | 进程存活状态，不加载模型做推理 |
| GET /api/documents | Bearer | 已登记文档、活动构建 |
| POST /api/upload | multipart file，可选target_doc_id/expected_active_build_id | 同步建库及发布结果 |
| GET /api/jobs/{job_id} | 实际任务ID | 保存的任务状态 |
| POST /api/images | multipart file | 临时查询图片image_id |
| POST /api/query | question、doc_ids、image_id、source_mode、public_queries | AnswerResponse或技术错误 |
| GET /api/queries/{query_id}/references/{evidence_id}/{source_index} | 回答中实际引用 | 已授权页/区域图或公开网页URL |

请求头Authorization: Bearer <令牌>。上传支持PDF、PNG、JPEG，由正式接收层校验真实媒体；单文件最大100MB，POST需要Content-Length。服务串行执行重任务，忙时返回429。更新文档显式校验预期旧构建，避免覆盖错误版本。

单进程持有模型实例，不使用reload或多个worker复制显存。对外部署由反向代理处理TLS和请求体限制。内部轨迹保存在var/queries；公开响应不返回文件路径或完整内部调用日志。多租户账号与组织权限不在单工作区接口中暗示已实现。
