"""网络搜索候选及本次查询可回放的网页证据。"""

from dataclasses import dataclass
from typing import Tuple
from visionscope.domain.evidence import WebSourceRef


@dataclass(frozen=True)
class SearchHit:
    """供应商搜索摘要，独立抓取成功前不称为正文。"""

    url: str
    title: str
    snippet: str
    published_at: str | None = None


@dataclass(frozen=True)
class WebEvidence:
    """有限网页文本、来源和抽取状态，按查询保存而非写入文档索引。"""

    source: WebSourceRef
    text: str
    extraction_status: str


@dataclass(frozen=True)
class WebResult:
    """空结果、局部抽取失败和整体搜索故障分别记录。"""

    evidence: Tuple[WebEvidence, ...]
    queries: Tuple[str, ...]
    warnings: Tuple[str, ...]
