# API与CLI：访问入口

HTTP和CLI复用application用例，入口不另写检索、计算或模型逻辑。React网页已接入同源API，提供文档选择、上传、附图问答和实际引用预览，操作与开发见[Web说明](../../frontend/README.md)。

CLI提供doctor/documents/status、ingest/ask/verify-file及model-check。HTTP提供带工作区Bearer认证的同步上传、任务查询、附图、问答和实际来源读取。

## 流程与契约

上传：文件限制与认证 → 临时接收 → IngestWorkflow → 构建发布结果。查询：可信工作区范围 → QueryRequest → QueryWorkflow → 公开AnswerResponse或ErrorResponse。来源：已保存查询的实际引用 → SourceService → 已授权图片或公开URL。

API的准确路由、输入输出与单进程部署命令见[HTTP服务](../service-api.md)。内部trace保留在var/queries，不直接返回浏览器。错误不暴露内部路径或密钥。

一个令牌对应一个受信工作区，重任务串行执行。未来多用户入口需要显式身份与文档授权设计，不能将客户端doc_ids直接作为权限。
