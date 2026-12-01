"""在固定快照内有界补充表格关联证据。

只从原始锚点遍历一次，依赖已持久父表与连续行边界，不根据相似
文字/文件名推断同表，也不把邻近关系当作问题已经获得充分答案。
"""

from typing import Tuple

from visionscope.domain.knowledge import KnowledgeSnapshot
from visionscope.domain.retrieval import (
    EvidenceLink, ExpandedRetrievalResult, ExpansionProfile, ExpansionTrace, RankedRetrievalResult,
)
from visionscope.knowledge.snapshots import SnapshotReader


class EvidenceExpander:
    """为排序结果补充同表邻组/截图，保留原候选与独立关联原因。"""

    def __init__(self, reader: SnapshotReader, *, profile: ExpansionProfile = ExpansionProfile()) -> None:
        """注入快照读取与最多3锚点/6新增块的可调预算。"""
        self._reader, self._profile = reader, profile

    def expand(self, ranked: RankedRetrievalResult, snapshot: KnowledgeSnapshot, *,
               access_scope: Tuple[str, ...], anchors: Tuple[Tuple[str, str], ...] | None = None) -> ExpandedRetrievalResult:
        """一次补取原始锚点的可靠表格关系，不重新检索或调用模型。

        Args:
            ranked: 同快照排序交付，原候选保持不变。
            snapshot: 已登记的固定发布视图。
            access_scope: 应用层当前文档访问权限。
            anchors: 可选(build_id, chunk_id)集合，须来自原召回候选。
                省略时按已评分文本、视觉、未评分文本次序选择表格行组。

        Returns:
            去重新增块、每条关联来源与已有命中/预算/歧义轨迹。
            没有锚点保持空，已有候选只记录关联，不重复占新增预算。

        Raises:
            ValueError: 视图、锚点或原块被修改。
            PermissionError: 当前范围越权。
        """
        builds = self._reader.validate_snapshot(snapshot, access_scope)
        if ranked.initial.snapshot_id != snapshot.snapshot_id:
            raise ValueError("Ranked evidence belongs to another snapshot")
        candidates = {(c.chunk.build_id, c.chunk.chunk_id): c.chunk for c in ranked.initial.candidates}
        if len(candidates) != len(ranked.initial.candidates) or any(b not in builds for b, _ in candidates):
            raise ValueError("Initial candidates contain duplicate or out-of-snapshot identities")
        if anchors is None:
            priority = [c.candidate for c in ranked.text] + list(ranked.visual) + [c for c, _ in ranked.unscored_text]
            chosen = []
            for candidate in priority:
                chunk = candidate.chunk
                key = (chunk.build_id, chunk.chunk_id)
                if key not in candidates or candidates[key] != chunk:
                    raise ValueError("Ranked candidate differs from initial evidence")
                if chunk.kind == "table_rows" and key not in chosen:
                    chosen.append(key)
            anchors = tuple(chosen[:self._profile.max_anchors])
        if (not isinstance(anchors, tuple) or any(not isinstance(k, tuple) or len(k) != 2
                or any(not isinstance(v, str) or not v for v in k) for k in anchors)
                or len(set(anchors)) != len(anchors) or len(anchors) > self._profile.max_anchors
                or any(k not in candidates for k in anchors)):
            raise ValueError("Anchors must be unique initial candidates within the expansion budget")
        added, links, traces = {}, [], []
        for key in anchors:
            anchor = candidates[key]
            neighborhood = self._reader.related_table_chunks(snapshot, anchor, access_scope=access_scope)
            if neighborhood.anchor != anchor:
                raise ValueError("Related evidence returned a different anchor")
            before, issues = len(added), list(neighborhood.issues)
            for chunk, relation in neighborhood.relations:
                target = (chunk.build_id, chunk.chunk_id)
                if (chunk.build_id != anchor.build_id or chunk.doc_id != anchor.doc_id
                        or chunk.parent_table_id != anchor.parent_table_id or target == key
                        or relation not in {"previous_row_group", "next_row_group", "same_table_image"}):
                    raise ValueError("Related evidence escaped the anchor table")
                existing = target in candidates
                if target not in candidates and target not in added:
                    if len(added) >= self._profile.max_added_chunks:
                        issues.append("added_chunk_budget")
                        continue
                    added[target] = chunk
                elif (candidates.get(target) if existing else added[target]) != chunk:
                    raise ValueError("Related evidence differs from an existing chunk")
                links.append(EvidenceLink(*key, *target, relation, existing))
            traces.append(ExpansionTrace(*key, len(added) - before, tuple(dict.fromkeys(issues))))
        return ExpandedRetrievalResult(ranked, tuple(added.values()), tuple(links), tuple(traces), self._profile)
