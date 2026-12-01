"""构建、查询和技术错误的公共响应结构。

向应用与访问入口提供稳定的结果语义，区分证据状态和技术失败。
本模块不执行HTTP状态映射或生成用户答案。"""

from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.evidence import DocumentSourceRef, WebSourceRef, UserImageSourceRef
from visionscope.domain.querying import QueryTrace


@dataclass(frozen=True)
class AnswerClaim:
    """单项用户可见结论，绑定目标和实际证据；kind标识核对路径。"""

    claim_id: str
    target: str
    text: str
    evidence_ids: Tuple[str, ...]
    kind: str


@dataclass(frozen=True)
class AnswerReference:
    """答案实际使用的文档位置、网页片段或会话附图来源。"""

    evidence_id: str
    sources: Tuple[DocumentSourceRef | WebSourceRef | UserImageSourceRef, ...]


@dataclass(frozen=True)
class AnswerResponse:
    """统一回答，不将模型/网络故障伪装为资料无答案。"""

    query_id: str
    execution_status: str
    answer_status: str
    answer: str
    claims: Tuple[AnswerClaim, ...]
    references: Tuple[AnswerReference, ...]
    missing: Tuple[str, ...]
    conflicts: Tuple[str, ...]
    technical_warnings: Tuple[str, ...]
    bundle_id: str
    bundle_revision: int


@dataclass(frozen=True)
class ErrorResponse:
    """无可用回答时的技术或输入错误，调用方另做HTTP映射。"""

    query_id: str
    code: str
    message: str
    retryable: bool = False
    execution_status: str = "failed"


@dataclass(frozen=True)
class QueryResult:
    """对外响应与内部执行轨迹分开返回，入口不默认公开整条轨迹。"""

    response: AnswerResponse | ErrorResponse
    trace: QueryTrace
