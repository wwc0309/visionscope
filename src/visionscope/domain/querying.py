"""查询请求、共享调用额度与阶段轨迹的数据契约。

权限与查询附图所属会话由可信应用传入；请求本身不能扩大访问范围。
轨迹记录组件行为和用量，不包含模型隐藏推理或供应商凭据。
"""

from dataclasses import dataclass
from typing import Tuple


class QueryFault(RuntimeError):
    """带稳定错误码的查询故障，公开消息不携带内部路径与响应原文。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code, self.retryable = code, retryable


@dataclass(frozen=True)
class QueryRequest:
    """明确的问题、文档和来源模式；image_id指向会话登记的附图。"""

    question: str
    doc_ids: Tuple[str, ...] = ()
    source_mode: str = "local_only"
    image_id: str | None = None
    public_queries: Tuple[str, ...] = ()


@dataclass(frozen=True)
class QueryLimits:
    """每问共享额度；补取最多一轮，失败调用也消耗额度。"""

    model_calls: int = 4
    search_calls: int = 2
    fetch_calls: int = 3
    supplements: int = 1
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        """拒绝负额度、无限时长及超过约定的一轮补取。"""
        import math
        if (any(type(v) is not int or v < 0 for v in
                (self.model_calls, self.search_calls, self.fetch_calls, self.supplements))
                or self.supplements > 1 or type(self.timeout_seconds) not in (int, float)
                or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0):
            raise ValueError("Invalid query limits")


@dataclass(frozen=True)
class StageEvent:
    """一次组件调用的阶段、额度类别、结果及耗时。"""

    stage: str
    kind: str
    status: str
    elapsed_ms: float
    code: str | None = None


@dataclass(frozen=True)
class QueryTrace:
    """可回放查询身份、材料版本和已消耗额度，正文由独立材料保存。"""

    query_id: str
    snapshot_id: str | None
    bundle_id: str | None
    bundle_revision: int | None
    model_calls: int
    search_calls: int
    fetch_calls: int
    supplements: int
    events: Tuple[StageEvent, ...]
    warnings: Tuple[str, ...]
    elapsed_ms: float
    model_usage: Tuple[Tuple[str, int], ...] = ()
    public_queries: Tuple[str, ...] = ()
    supplement_queries: Tuple[str, ...] = ()
    build_ids: Tuple[str, ...] = ()
    selected_evidence_ids: Tuple[str, ...] = ()
    decision_status: str | None = None


@dataclass(frozen=True)
class EvidenceQuote:
    """语义判断引用的原文字片段；图片引用的quote为空字符串。"""

    evidence_id: str
    quote: str


@dataclass(frozen=True)
class SemanticFinding:
    """针对question或operation_N的支持状态和实际证据。"""

    target: str
    status: str
    evidence_ids: Tuple[str, ...]
    quotes: Tuple[EvidenceQuote, ...]
    missing: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SemanticAssessment:
    """与准确材料版本绑定的模型判断；不能覆盖明确工具阻断。"""

    bundle_id: str
    revision: int
    content_hash: str
    findings: Tuple[SemanticFinding, ...]
    model_profile: str


@dataclass(frozen=True)
class ModelReply:
    """一次模型响应及供应商报告的用量，不含隐式重试。"""

    text: str
    model_profile: str
    usage: Tuple[Tuple[str, int], ...] = ()
