"""协调源文件接收、文档准备、索引构建与发布。

接收建库请求，返回任务状态和构建结果。
负责执行顺序与错误收口，解析和发布分别委托对应业务组件。"""

from visionscope.domain.ingestion import IngestRequest, IngestResult
from visionscope.domain.knowledge import PublicationConflictError
from visionscope.infrastructure.ingest_jobs import BuildBusyError


class IngestWorkflow:
    """同步文件建库用例；草稿可恢复，发布成功才交付可查询身份。"""

    def __init__(self, builds, preparer, encoder, indexes, jobs, *, parser_profile: str, index_profile: str):
        """绑定版本化准备/编码配置，任务不接受客户端任意模型配置。"""
        if not parser_profile or not index_profile:
            raise ValueError('Versioned preparation and indexing profiles are required')
        self._builds, self._preparer, self._encoder = builds, preparer, encoder
        self._indexes, self.jobs = indexes, jobs
        self._parser_profile, self._index_profile = parser_profile, index_profile

    def run(self, request: IngestRequest, *, access_scope: tuple[str, ...] = ()) -> IngestResult:
        """接收已完成的本地文件，准备、保存、编码并一致发布。

        更新目标必须在可信access_scope内，发布核对调用方预期旧版本。
        已保存的材料/索引直接校验复用，缺失阶段重新执行；损坏不当作
        缺失覆盖。KeyboardInterrupt记录interrupted后交回调用方。
        """
        source = job = document = None
        try:
            if request.target_doc_id is None and request.expected_active_build_id is not None:
                raise ValueError('A version expectation requires an update target')
            if request.target_doc_id is not None and request.target_doc_id not in access_scope:
                raise PermissionError('Update target is outside the access scope')
            source, context = self._builds.begin_build(request.file_path, parser_profile=self._parser_profile,
                index_profile=self._index_profile, target_doc_id=request.target_doc_id)
            job = self.jobs.begin(source.build_id)
            self.jobs.advance(job.job_id, 'parsing')
            try:
                document = self._builds.load_prepared(source.build_id)
            except KeyError:
                document = self._preparer.prepare(source, context)
                self._builds.save_prepared(document)
            self.jobs.advance(job.job_id, 'indexing')
            try:
                self._indexes.load(source.build_id)
            except KeyError:
                self._builds.save_index(self._encoder.encode(document))
            self.jobs.advance(job.job_id, 'publishing')
            receipt = self._builds.publish(source.build_id, expected_active_build_id=request.expected_active_build_id)
            self.jobs.finish(job.job_id, 'succeeded')
            return IngestResult('published', source.doc_id, source.build_id, job.job_id, receipt.reused,
                len(document.pages), len(document.chunks), len(document.tables), document.execution_status)
        except KeyboardInterrupt:
            if job:
                self.jobs.finish(job.job_id, 'interrupted', 'USER_INTERRUPTED')
            raise
        except Exception as error:
            code = ('BUILD_BUSY' if isinstance(error, BuildBusyError) else
                    'PUBLICATION_CONFLICT' if isinstance(error, PublicationConflictError) else
                    'ACCESS_DENIED' if isinstance(error, PermissionError) else type(error).__name__)
            if job:
                self.jobs.finish(job.job_id, 'failed', code)
            return IngestResult('failed', source.doc_id if source else None, source.build_id if source else None,
                job.job_id if job else None, error_code=code)
