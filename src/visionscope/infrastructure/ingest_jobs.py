"""SQLite建库任务日志和单构建执行互斥，发布仍由PublicationStore负责。"""

from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from visionscope.domain.ingestion import IngestJob


class BuildBusyError(RuntimeError):
    """同一构建已有未结束的准备任务，不能同时覆盖不可变材料。"""


class SqliteIngestJobs:
    """持久记录同步离线任务；进程硬退出后由显式恢复命令解除占用。"""

    def __init__(self, path: Path):
        """初始化同一知识库内的任务表，要求构建登记表已经存在。"""
        self._path = Path(path)
        with closing(self._connect()) as connection:
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS ingest_jobs (
                    job_id TEXT PRIMARY KEY,
                    build_id TEXT NOT NULL REFERENCES document_builds(build_id),
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    error_code TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_running_ingest
                    ON ingest_jobs(build_id) WHERE status='running';
            ''')

    def _connect(self):
        """创建有外键约束的连接，调用方管理事务与关闭。"""
        connection = sqlite3.connect(self._path, timeout=10)
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    def begin(self, build_id: str) -> IngestJob:
        """原子取得指定构建的执行位置，已有running任务则拒绝。"""
        identity = 'ingest_' + uuid4().hex
        with closing(self._connect()) as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute("SELECT 1 FROM ingest_jobs WHERE build_id=? AND status='running'", (build_id,)).fetchone():
                raise BuildBusyError('An ingest job is already running')
            connection.execute("INSERT INTO ingest_jobs(job_id,build_id,status,stage) VALUES (?,?,'running','registered')",
                               (identity, build_id))
        return self.get(identity)

    def advance(self, job_id: str, stage: str) -> None:
        """按顺序推进parsing/indexing/publishing，不修改已发布构建状态。"""
        previous = {'parsing': 'registered', 'indexing': 'parsing', 'publishing': 'indexing'}
        if stage not in previous:
            raise ValueError('Unknown ingest stage')
        with closing(self._connect()) as connection, connection:
            row = connection.execute('SELECT build_id,status,stage FROM ingest_jobs WHERE job_id=?', (job_id,)).fetchone()
            if row is None or row[1:] != ('running', previous[stage]):
                raise ValueError('Invalid ingest stage transition')
            connection.execute('UPDATE ingest_jobs SET stage=? WHERE job_id=?', (stage, job_id))
            if stage != 'publishing':
                connection.execute("UPDATE document_builds SET status=? WHERE build_id=? AND status!='published'", (stage, row[0]))

    def finish(self, job_id: str, status: str, error_code: str | None = None) -> None:
        """结束执行；成功须确认已发布，失败不改变旧活动构建或发布状态。"""
        if status not in {'succeeded', 'failed', 'interrupted'}:
            raise ValueError('Invalid ingest terminal status')
        with closing(self._connect()) as connection, connection:
            row = connection.execute('SELECT build_id,status,stage FROM ingest_jobs WHERE job_id=?', (job_id,)).fetchone()
            if row is None or row[1] != 'running':
                raise ValueError('Job is not running')
            build_status = connection.execute('SELECT status FROM document_builds WHERE build_id=?', (row[0],)).fetchone()[0]
            if status == 'succeeded' and (row[2] != 'publishing' or build_status != 'published'):
                raise ValueError('Publication must commit before job success')
            connection.execute('UPDATE ingest_jobs SET status=?,error_code=?,finished_at=CURRENT_TIMESTAMP WHERE job_id=?',
                               (status, error_code, job_id))
            if status != 'succeeded':
                connection.execute("UPDATE document_builds SET status=? WHERE build_id=? AND status!='published'",
                                   (status, row[0]))

    def get(self, job_id: str) -> IngestJob:
        """按任务身份恢复状态，不猜测运行进程是否已停止。"""
        with closing(self._connect()) as connection:
            row = connection.execute('SELECT job_id,build_id,status,stage,error_code FROM ingest_jobs WHERE job_id=?', (job_id,)).fetchone()
        if row is None:
            raise KeyError('Ingest job does not exist')
        return IngestJob(*row)

    def documents(self) -> tuple[dict, ...]:
        """列出本地工作区逻辑文档及活动版本，供单用户离线CLI选择。"""
        with closing(self._connect()) as connection:
            connection.row_factory = sqlite3.Row
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_document_builds'").fetchone():
                return tuple(dict(row) for row in connection.execute(
                    'SELECT doc_id,display_name,NULL AS active_build_id FROM documents ORDER BY doc_id'))
            rows = connection.execute('SELECT d.doc_id,d.display_name,a.build_id AS active_build_id '
                'FROM documents d LEFT JOIN active_document_builds a USING(doc_id) ORDER BY d.doc_id').fetchall()
        return tuple(dict(row) for row in rows)
