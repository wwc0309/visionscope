"""离线建库请求、持久任务与文件级交付，不承载HTTP对象。"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class IngestRequest:
    """本地文件及可选更新目标；更新必须明确预期活动版本。"""

    file_path: Path
    target_doc_id: str | None = None
    expected_active_build_id: str | None = None


@dataclass(frozen=True)
class IngestJob:
    """单次执行记录；失败和中断保留阶段，重试建立新job。"""

    job_id: str
    build_id: str
    status: str
    stage: str
    error_code: str | None


@dataclass(frozen=True)
class IngestResult:
    """仅发布提交完成才返回published，局部解析质量单独记录。"""

    status: str
    doc_id: str | None
    build_id: str | None
    job_id: str | None
    reused: bool = False
    pages: int = 0
    chunks: int = 0
    tables: int = 0
    preparation_status: str | None = None
    error_code: str | None = None
