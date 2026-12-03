"""提供文档、任务、查询与来源访问接口。

校验请求并调用应用用例，将规范结果映射为HTTP响应。
路由不实现文档解析、检索、计算或模型加载。"""

from dataclasses import asdict
import hmac
import json
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from visionscope.bootstrap import RuntimeConfig, build_runtime
from visionscope.domain.ingestion import IngestRequest
from visionscope.domain.querying import QueryRequest


class QueryBody(BaseModel):
    """单工作区查询请求；权限来自服务配置，客户端只选择文档范围。"""

    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, max_length=16000)
    doc_ids: list[str] = Field(default_factory=list, max_length=100)
    image_id: str | None = None
    source_mode: Literal['local_only', 'web_allowed'] = 'local_only'
    public_queries: list[str] = Field(default_factory=list, max_length=2)


def create_app(config=None, *, runtime=None, token=None) -> FastAPI:
    """创建带Bearer认证的单工作区API；runtime注入用于组件验证。

    上传同步完成建库，查询返回公开响应；完整内部轨迹保存在var。
    一个进程持有模型和业务组件，外部部署使用反向代理提供TLS。
    """
    config = config or RuntimeConfig.from_env(Path(os.environ.get('VISION_ROOT', '.')).resolve())
    token = token if token is not None else os.environ.get('VISION_API_TOKEN', '')
    if len(token) < 24:
        raise ValueError('VISION_API_TOKEN must contain at least 24 characters')
    runtime = runtime or build_runtime(config)
    gate = BoundedSemaphore(1)
    app = FastAPI(title='VisionScope', version='0.2.0')
    auth = HTTPBearer()
    max_bytes = 100_000_000
    temp_root = Path(config.root) / 'var/tmp/api'
    temp_root.mkdir(parents=True, exist_ok=True)

    def authorize(credentials: HTTPAuthorizationCredentials = Depends(auth)):
        """校验工作区令牌，返回服务分配的附图所有者身份。"""
        if not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
            raise HTTPException(401, 'Invalid API token')
        return 'api-workspace'

    def slot():
        """为建库/查询占用单个重任务槽，完成或异常时释放。"""
        if not gate.acquire(blocking=False):
            raise HTTPException(429, 'Workspace is busy; retry after the current operation')
        try:
            yield
        finally:
            gate.release()

    def scope():
        """从持久工作区获取文档权限，不使用客户端声明作授权。"""
        return tuple(item['doc_id'] for item in runtime.ingest.jobs.documents())

    @app.middleware('http')
    async def limit_body(request: Request, call_next):
        """解析请求前认证并限制声明和实际接收字节数。"""
        if request.url.path.startswith('/api/'):
            provided = request.headers.get('authorization', '')
            if not provided.startswith('Bearer ') or not hmac.compare_digest(provided[7:].encode(), token.encode()):
                return JSONResponse({'detail': 'Invalid API token'}, status_code=401)
        if request.method == 'POST':
            try:
                length = int(request.headers.get('content-length', '-1'))
            except ValueError:
                return JSONResponse({'detail': 'Invalid Content-Length'}, status_code=400)
            if length < 0 or request.headers.get('transfer-encoding'):
                return JSONResponse({'detail': 'A bounded Content-Length is required'}, status_code=411)
            if length > max_bytes + 1_000_000:
                return JSONResponse({'detail': 'Upload too large'}, status_code=413)
            received, original_receive = 0, request._receive
            async def bounded_receive():
                nonlocal received
                message = await original_receive()
                received += len(message.get('body', b''))
                if received > max_bytes + 1_000_000:
                    raise HTTPException(413, 'Upload too large')
                return message
            request._receive = bounded_receive
        return await call_next(request)

    @app.exception_handler(Exception)
    async def internal_error(request, error):
        logging.getLogger(__name__).exception('API operation failed', exc_info=error)
        return JSONResponse({'detail': 'Operation failed; consult the server log'}, status_code=500)

    @app.exception_handler(ValueError)
    async def invalid_input(request, error):
        return JSONResponse({'detail': 'Invalid request or inconsistent runtime configuration'}, status_code=400)

    @app.exception_handler(KeyError)
    async def missing(request, error):
        return JSONResponse({'detail': 'Resource not found'}, status_code=404)

    @app.exception_handler(PermissionError)
    async def forbidden(request, error):
        return JSONResponse({'detail': 'Resource is outside the workspace scope'}, status_code=403)

    @app.get('/health')
    def health():
        """返回进程存活状态；模型质量由专门评测验证。"""
        return {'status': 'ok'}

    @app.get('/api/documents', dependencies=[Depends(authorize)])
    def documents():
        """返回当前工作区登记文档及活动构建。"""
        return {'documents': runtime.ingest.jobs.documents()}

    @app.get('/api/jobs/{job_id}', dependencies=[Depends(authorize)])
    def job(job_id: str):
        """根据不透明任务身份恢复持久状态。"""
        return asdict(runtime.ingest.jobs.get(job_id))

    def save_upload(file, directory):
        """分批写入临时文件，拒绝目录路径和超限字节。"""
        name = file.filename or ''
        if not name or any(x in name for x in ('/', '\\', ':')) or name in {'.', '..'}:
            raise HTTPException(400, 'A simple filename is required')
        path, size = Path(directory) / name, 0
        with path.open('xb') as output:
            while block := file.file.read(1024 * 1024):
                size += len(block)
                if size > max_bytes:
                    raise HTTPException(413, 'Upload too large')
                output.write(block)
        return path

    @app.post('/api/upload', dependencies=[Depends(authorize), Depends(slot)])
    def upload(file: UploadFile = File(...), target_doc_id: str | None = Form(None),
               expected_active_build_id: str | None = Form(None)):
        """接收PDF/PNG/JPEG，调用同步建库；更新时核对预期旧版本。"""
        try:
            with TemporaryDirectory(dir=temp_root) as directory:
                path = save_upload(file, directory)
                result = runtime.ingest.run(IngestRequest(path, target_doc_id, expected_active_build_id), access_scope=scope())
                return JSONResponse(asdict(result), status_code=200 if result.status == 'published' else 422)
        finally:
            file.file.close()

    @app.post('/api/images', dependencies=[Depends(slot)])
    def image(file: UploadFile = File(...), owner=Depends(authorize)):
        """登记短期查询附图，返回image_id，不自动将其加入文档库。"""
        try:
            with TemporaryDirectory(dir=temp_root) as directory:
                return asdict(runtime.images.register(save_upload(file, directory), owner_ref=owner))
        finally:
            file.file.close()

    @app.post('/api/query', dependencies=[Depends(slot)])
    def query(body: QueryBody, owner=Depends(authorize)):
        """调用正式查询流，只返回公开回答；原文路径与内部轨迹不进响应。"""
        result = runtime.query.run(QueryRequest(body.question, tuple(body.doc_ids), body.source_mode,
            body.image_id, tuple(body.public_queries)), access_scope=scope(), owner_ref=owner)
        response = asdict(result.response)
        return JSONResponse(response, status_code=200 if response.get('execution_status') != 'failed' else 422)

    @app.get('/api/queries/{query_id}/references/{evidence_id}/{source_index}')
    def reference(query_id: str, evidence_id: str, source_index: int,
                  view: Literal['source', 'page'] = 'source', owner=Depends(authorize)):
        """解析实际引用；可选择该引用的整页图，不接受任意页码、路径或URL。"""
        if not re.fullmatch(r'query_[0-9a-f]{32}', query_id) or source_index < 0:
            raise HTTPException(400, 'Invalid reference identity')
        from visionscope.infrastructure.prepared_codec import decode_record
        from visionscope.domain.knowledge import KnowledgeSnapshot
        from visionscope.domain.evidence import DocumentSourceRef, UserImageSourceRef, WebSourceRef
        try:
            artifact = json.loads((Path(config.root) / 'var/queries' / (query_id + '.json')).read_text(encoding='utf-8'))
            refs = artifact['result']['response']['references']
            source = next(r for r in refs if r['evidence_id'] == evidence_id)['sources'][source_index]
        except (FileNotFoundError, StopIteration, IndexError, KeyError):
            raise HTTPException(404, 'Reference not found') from None
        cls = {'document': DocumentSourceRef, 'user_image': UserImageSourceRef, 'web': WebSourceRef}[source['source_kind']]
        ref = decode_record(json.dumps(source), cls)
        snapshot = decode_record(json.dumps(artifact['snapshot']), KnowledgeSnapshot) if artifact['snapshot'] else None
        resolved = runtime.sources.resolve(ref, snapshot=snapshot, access_scope=scope(), owner_ref=owner, view=view)
        if isinstance(resolved, Path):
            actual_view = view if isinstance(ref, DocumentSourceRef) else 'source'
            return FileResponse(resolved, media_type='image/png', headers={
                'X-VisionScope-Source-View': actual_view,
                'Cache-Control': 'private, no-store',
            })
        return {'url': resolved}

    from visionscope.api.web import mount_web
    mount_web(app, config.root)
    return app
