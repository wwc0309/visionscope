"""分配视觉候选并对可读文本执行有界重排。

文字相关性logit、RRF及CLIP原分数分别保留。超预算/超长文字
仍保留未评分原因，纯图不进入文字模型，最终上下文另由回答层选择。
"""

import math
from typing import Callable

from visionscope.domain.ports import TextReranker
from visionscope.domain.retrieval import RankedRetrievalResult, RerankedCandidate, RetrievalResult


def allocate_pools(regions: tuple, pages: tuple, region_k: int, page_k: int, *, key: Callable) -> tuple:
    """按两池预算保留候选，缺额由另一池回填，再按同路排序。

    输入各池已排序且互斥；回填总数不超过region_k+page_k。
    本函数不产生新的路由权重，也不将跨模型分数相加。
    """
    selected = list(regions[:region_k]) + list(pages[:page_k])
    remaining = sorted((*regions[region_k:], *pages[page_k:]), key=key)
    selected.extend(remaining[:max(0, region_k + page_k - len(selected))])
    return tuple(sorted(selected, key=key))


class CandidateRanker:
    """文本按RRF选入重排预算，视觉按独立预算交付。"""

    def __init__(self, reranker: TextReranker) -> None:
        """注入问题/段落对评分端口，不加载模型。"""
        self._reranker = reranker

    def rank(self, question: str, result: RetrievalResult) -> RankedRetrievalResult:
        """重排最多20个可读候选，保留未评分文字及独立视觉位置。

        Args:
            question: 与初召回对应的完整问题。
            result: 同快照的原始融合交付，保留RRF及所有来源。

        Returns:
            按logit排序的文字、未评分原因、独立视觉候选及模型身份。

        Raises:
            ValueError: 问题或模型评分数量/状态/数值非法。
            Exception: 模型技术失败继续向上传播。
        """
        if not isinstance(question, str) or not question.strip():
            raise ValueError("A nonempty question is required")
        profile = result.profile
        texts = tuple(c for c in result.candidates if c.chunk.retrieval_text.strip())
        selected = texts[:profile.rerank_top_k]
        unscored = [(c, "rerank_budget") for c in texts[profile.rerank_top_k:]]
        scored, identity = [], None
        if selected:
            batch = self._reranker.score(question, tuple(c.chunk.retrieval_text for c in selected))
            if (not batch.model_profile or not (len(batch.scores) == len(batch.token_counts)
                    == len(batch.statuses) == len(selected))):
                raise ValueError("Reranker output count or identity mismatch")
            identity = batch.model_profile
            for candidate, score, count, status in zip(selected, batch.scores, batch.token_counts, batch.statuses):
                if type(count) is not int or count < 1:
                    raise ValueError("Invalid reranker pair length")
                if status == "pair_too_long" and score is None:
                    unscored.append((candidate, status))
                elif status == "scored" and type(score) in (int, float) and math.isfinite(score):
                    scored.append(RerankedCandidate(candidate, float(score), count))
                else:
                    raise ValueError("Invalid reranker score/status")
        scored.sort(key=lambda c: (-c.score, -c.candidate.rrf_score, c.candidate.chunk.build_id, c.candidate.chunk.chunk_id))
        def visual_key(candidate):
            ranks = [m.rank for m in candidate.matches if m.route == "clip"]
            return (min(ranks) if ranks else math.inf, -candidate.rrf_score, candidate.chunk.build_id, candidate.chunk.chunk_id)
        visual = tuple(c for c in result.candidates if c.chunk.asset_ids and c.chunk.kind in
                       {"image", "table_image", "region_image", "page_image"})
        regions = tuple(sorted((c for c in visual if c.chunk.kind != "page_image"), key=visual_key))
        pages = tuple(sorted((c for c in visual if c.chunk.kind == "page_image"), key=visual_key))
        chosen = allocate_pools(regions, pages, profile.visual_region_k, profile.visual_page_k, key=visual_key)
        return RankedRetrievalResult(result, tuple(scored), tuple(unscored), chosen, identity)
