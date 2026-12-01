"""多路召回的配置、路内轨迹及融合候选。

候选保留实际证据块和每条路线的独立名次，不将不同模型分数
混作概率。初召回交付不等同于最终生成上下文。
"""

import math
from dataclasses import dataclass
from typing import Tuple

from visionscope.domain.evidence import EvidenceChunk


@dataclass(frozen=True)
class RetrievalProfile:
    """初召回与加权RRF参数，默认值为可评测调整的项目起点。"""

    bm25_top_k: int = 15
    bge_top_k: int = 20
    clip_top_k: int = 10
    rrf_constant: int = 60
    bm25_weight: float = .3
    bge_weight: float = .4
    clip_weight: float = .3
    rerank_top_k: int = 20
    visual_region_k: int = 8
    visual_page_k: int = 2

    def __post_init__(self) -> None:
        """拒绝非法预算、布尔整数及非有限/非正渠道权重。"""
        if any(type(n) is not int or n < 1 for n in (self.bm25_top_k, self.bge_top_k, self.clip_top_k, self.rrf_constant)):
            raise ValueError("Retrieval counts and RRF constant must be positive integers")
        if any(type(w) not in (int, float) or not math.isfinite(w) or w <= 0
               for w in (self.bm25_weight, self.bge_weight, self.clip_weight)):
            raise ValueError("Route weights must be finite and positive")
        if (type(self.rerank_top_k) is not int or self.rerank_top_k < 1
                or any(type(k) is not int or k < 0 for k in (self.visual_region_k, self.visual_page_k))
                or self.visual_region_k + self.visual_page_k != self.clip_top_k):
            raise ValueError("Visual pool budgets must sum to clip_top_k; rerank budget must be positive")


@dataclass(frozen=True)
class RouteMatch:
    """一个证据在单路的有效名次、原分数及RRF贡献。"""

    route: str
    rank: int
    raw_score: float
    contribution: float
    space_id: str | None = None
    asset_id: str | None = None
    pool: str | None = None
    pool_rank: int | None = None


@dataclass(frozen=True)
class RetrievalCandidate:
    """带来源原块的融合候选；纯图片仍保留图像资源。"""

    chunk: EvidenceChunk
    rrf_score: float
    matches: Tuple[RouteMatch, ...]


@dataclass(frozen=True)
class RouteTrace:
    """单路召回数量、空间、耗时与ok/empty/skipped状态。"""

    route: str
    requested_k: int
    returned_count: int
    unique_count: int
    space_id: str | None
    elapsed_ms: float
    status: str


@dataclass(frozen=True)
class RetrievalResult:
    """同一快照的初召回交付，后续再按重排与证据预算筛选。"""

    snapshot_id: str
    candidates: Tuple[RetrievalCandidate, ...]
    traces: Tuple[RouteTrace, ...]
    profile: RetrievalProfile


@dataclass(frozen=True)
class RerankBatch:
    """问题/段落对的同序评分，超限保留None及明确状态。"""

    model_profile: str
    scores: Tuple[float | None, ...]
    token_counts: Tuple[int, ...]
    statuses: Tuple[str, ...]


@dataclass(frozen=True)
class RerankedCandidate:
    """保留原候选、重排logit及完整句对长度。"""

    candidate: RetrievalCandidate
    score: float
    token_count: int


@dataclass(frozen=True)
class RankedRetrievalResult:
    """分开交付已评分文本、未评分材料与视觉候选，不混加分数。"""

    initial: RetrievalResult
    text: Tuple[RerankedCandidate, ...]
    unscored_text: Tuple[Tuple[RetrievalCandidate, str], ...]
    visual: Tuple[RetrievalCandidate, ...]
    reranker_profile: str | None


@dataclass(frozen=True)
class ExpansionProfile:
    """结构关联扩展预算，仅一次遍历原始锚点，不递归扩散。"""

    max_anchors: int = 3
    max_added_chunks: int = 6

    def __post_init__(self) -> None:
        """只接受非负新增预算和正锚点预算。"""
        if (type(self.max_anchors) is not int or self.max_anchors < 1
                or type(self.max_added_chunks) is not int or self.max_added_chunks < 0):
            raise ValueError("Invalid evidence expansion budget")


@dataclass(frozen=True)
class EvidenceLink:
    """关联来源及原因，不赋予关联材料虚构的检索/重排分数。"""

    anchor_build_id: str
    anchor_chunk_id: str
    related_build_id: str
    related_chunk_id: str
    relation: str
    already_retrieved: bool


@dataclass(frozen=True)
class ExpansionTrace:
    """锚点的处理状态、实际新增数量及关联/预算问题。"""

    build_id: str
    chunk_id: str
    added_count: int
    issues: Tuple[str, ...]


@dataclass(frozen=True)
class ExpandedRetrievalResult:
    """原排序结果、去重新增材料及关联轨迹，交需求/工具/证据准备。"""

    ranked: RankedRetrievalResult
    added: Tuple[EvidenceChunk, ...]
    links: Tuple[EvidenceLink, ...]
    traces: Tuple[ExpansionTrace, ...]
    profile: ExpansionProfile
