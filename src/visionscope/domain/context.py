"""实际回答材料及与该材料绑定的证据判断。

只引用已选入输入的证据，未装入的检索命中不冒充回答依据。
预算计数方式由实际生成适配器注入，报告保留规则版本。
"""

from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.evidence import DocumentSourceRef, WebSourceRef, UserImageSourceRef
from visionscope.domain.planning import QueryPlan
from visionscope.domain.querying import SemanticAssessment


@dataclass(frozen=True)
class EvidenceBudget:
    """完整输入上限与输出预留；文字/图像数量是额外资源上限。"""

    context_tokens: int = 8192
    output_reserve: int = 1024
    max_text_groups: int = 8
    max_images: int = 2

    def __post_init__(self) -> None:
        """拒绝无效或无法预留输出的预算。"""
        values = (self.context_tokens, self.output_reserve, self.max_text_groups, self.max_images)
        if any(type(value) is not int or value < 0 for value in values) or self.context_tokens <= self.output_reserve:
            raise ValueError("Invalid evidence input/output budget")


@dataclass(frozen=True)
class EvidenceGroup:
    """完整文字证据组，计算与全部原操作数作为不可拆的一组。"""

    evidence_id: str
    kind: str
    text: str
    sources: Tuple[DocumentSourceRef | WebSourceRef | UserImageSourceRef, ...]
    table_keys: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class EvidenceImage:
    """实际输入图像身份与文档来源，不以文字描述替代原图。"""

    evidence_id: str
    asset_id: str
    sources: Tuple[DocumentSourceRef | WebSourceRef | UserImageSourceRef, ...]
    required: bool = False


@dataclass(frozen=True)
class OperationSupport:
    """单操作基于可见证据的supported/missing/conflict/uncertain状态。"""

    operation_index: int
    status: str
    evidence_ids: Tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class EvidenceOmission:
    """候选/图像未进入实际输入的原因，不据此断言原资料不存在。"""

    identity: str
    reason: str


@dataclass(frozen=True)
class EvidenceBundle:
    """精确输入文本/图片清单和预算，内容摘要绑定支持状态与版本。"""

    bundle_id: str
    revision: int
    snapshot_id: str
    plan: QueryPlan
    groups: Tuple[EvidenceGroup, ...]
    images: Tuple[EvidenceImage, ...]
    supports: Tuple[OperationSupport, ...]
    omitted: Tuple[EvidenceOmission, ...]
    missing_required_images: Tuple[str, ...]
    system_text: str
    input_text: str
    input_tokens: int
    counter_profile: str
    budget: EvidenceBudget
    content_hash: str


@dataclass(frozen=True)
class EvidenceDecision:
    """绑定材料版本的规则判定，语义模型不能覆盖明确工具约束。"""

    bundle_id: str
    revision: int
    content_hash: str
    status: str
    supported_operations: Tuple[int, ...]
    missing_operations: Tuple[int, ...]
    conflict_operations: Tuple[int, ...]
    uncertain_operations: Tuple[int, ...]
    reasons: Tuple[str, ...]
    semantic: SemanticAssessment | None = None
