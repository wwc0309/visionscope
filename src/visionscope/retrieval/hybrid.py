"""融合关键词、文本语义和图文检索的证据候选。

接收问题、计划、快照及可选附图，返回有来源的候选和阶段记录。
当前接入文字问题的三路初召回与加权RRF，后续排序沿该交付扩展。
不生成最终答案，不修改知识库索引或活动版本。
"""

import math
from dataclasses import replace
from time import perf_counter
from typing import Mapping, Tuple

from visionscope.domain.indexes import IndexHit
from visionscope.domain.knowledge import KnowledgeSnapshot
from visionscope.domain.ports import TextEncoder, VisionEncoder
from visionscope.domain.retrieval import RetrievalCandidate, RetrievalProfile, RetrievalResult, RouteMatch, RouteTrace
from visionscope.knowledge.snapshots import SnapshotReader
from visionscope.retrieval.ranking import allocate_pools


_ROUTES = ("bm25", "bge", "clip")


def _unique(hits: Tuple[IndexHit, ...]) -> Tuple[IndexHit, ...]:
    """保留单路首次命中的证据身份，重复项不占名次或再次计权。"""
    found, result = set(), []
    for hit in hits:
        if (not isinstance(hit, IndexHit) or not isinstance(hit.build_id, str) or not hit.build_id
                or not isinstance(hit.chunk_id, str) or not hit.chunk_id
                or type(hit.score) not in (int, float) or not math.isfinite(hit.score)):
            raise ValueError("Invalid route hit identity or score")
        key = (hit.build_id, hit.chunk_id)
        if key not in found:
            found.add(key)
            result.append(hit)
    return tuple(result)


def weighted_rrf(rankings: Mapping[str, Tuple[IndexHit, ...]], profile: RetrievalProfile) -> tuple:
    """按单路有效名次融合，不相加BM25、BGE或CLIP原分数。

    Args:
        rankings: 各路已按相关度排序的候选，可省略没有结果的路线。
        profile: 正权重与RRF常数；名次从1开始。

    Returns:
        按融合分降序的(build_id, chunk_id, score, matches)元组。
        平分按构建/块身份稳定排序；同源块跨路汇总、跨来源不合并。

    Raises:
        ValueError: 未知路线、非法命中或单路有效数量超过配置。
    """
    if set(rankings) - set(_ROUTES):
        raise ValueError("Unknown retrieval route")
    totals, matches = {}, {}
    for route in _ROUTES:
        hits = _unique(rankings.get(route, ()))
        if len(hits) > getattr(profile, route + "_top_k"):
            raise ValueError("Route exceeded its configured candidate budget")
        for rank, hit in enumerate(hits, 1):
            contribution = getattr(profile, route + "_weight") / (profile.rrf_constant + rank)
            key = (hit.build_id, hit.chunk_id)
            totals[key] = totals.get(key, 0.) + contribution
            if not math.isfinite(totals[key]):
                raise ValueError("RRF weights produced a non-finite fused score")
            matches.setdefault(key, []).append(RouteMatch(route, rank, hit.score, contribution, hit.space_id, hit.asset_id))
    return tuple((build, chunk, totals[(build, chunk)], tuple(matches[(build, chunk)]))
                 for build, chunk in sorted(totals, key=lambda key: (-totals[key], *key)))


def _encode_query(encoder, question: str):
    """核对一条完整查询的数量、实际空间、维数及归一化输出。"""
    batch = encoder.encode_texts((question,))
    if (batch.modality != "text" or batch.space != encoder.space or len(batch.vectors) != 1
            or len(batch.token_counts) != 1 or type(batch.token_counts[0]) is not int or batch.token_counts[0] < 1
            or type(batch.space.dimension) is not int or batch.space.dimension < 1 or batch.space.normalized is not True):
        raise ValueError("Query encoder returned incompatible metadata")
    vector = batch.vectors[0]
    if (len(vector) != batch.space.dimension or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
            or not math.isclose(sum(v*v for v in vector), 1., abs_tol=1e-4)):
        raise ValueError("Query encoder returned an invalid normalized vector")
    return batch.space, vector


def _encode_image_query(encoder, asset_id: str):
    """为应用已授权的查询附图编码，检查实际对齐空间和图像批次。"""
    batch = encoder.encode_images((asset_id,))
    if (batch.modality != 'image' or batch.space != encoder.space or batch.token_counts
            or len(batch.vectors) != 1 or batch.space.normalized is not True):
        raise ValueError('Invalid image query metadata')
    vector = batch.vectors[0]
    if (len(vector) != batch.space.dimension or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
            or not math.isclose(sum(v*v for v in vector), 1., abs_tol=1e-4)):
        raise ValueError('Invalid normalized image query vector')
    return batch.space, vector


class HybridRetriever:
    """在已发布固定快照内执行三路初召回，保留融合与路内轨迹。"""

    def __init__(self, reader: SnapshotReader, text: TextEncoder, vision: VisionEncoder,
                 *, profile: RetrievalProfile = RetrievalProfile()) -> None:
        """注入快照读取和独立编码空间，复用模型实例及固定配置。"""
        self._reader, self._text, self._vision, self._profile = reader, text, vision, profile

    def retrieve(self, question: str, snapshot: KnowledgeSnapshot, *,
                 access_scope: Tuple[str, ...], query_image_asset_id: str | None = None) -> RetrievalResult:
        """为文字问题召回带来源的候选，保留全部融合结果供后续排序。

        Args:
            question: 完整文字问题，不静默截断或自动改写。
            snapshot: 已登记的固定发布视图。
            access_scope: 可信应用层提供的当前文档权限。
            query_image_asset_id: 应用已校验会话所属的附图，CLIP路线以图搜图。

        Returns:
            原块、加权RRF分数、逐路名次/原分数及数量/耗时轨迹。
            空快照不调用模型；某路正常无命中记录empty。

        Raises:
            PermissionError: 当前权限不足。
            ValueError: 查询、快照、编码空间或搜索输出不合法。
            Exception: 模型/索引技术错误向上传播，不伪装成无资料。
        """
        if not isinstance(question, str) or not question.strip():
            raise ValueError("A nonempty text question is required")
        builds = self._reader.validate_snapshot(snapshot, access_scope)
        profile = self._profile
        if not builds:
            traces = tuple(RouteTrace(r, getattr(profile, r + "_top_k"), 0, 0, None, 0., "skipped") for r in _ROUTES)
            return RetrievalResult(snapshot.snapshot_id, (), traces, profile)
        rankings, traces, visual_positions = {}, [], {}
        for route in _ROUTES:
            started = perf_counter()
            space_id = None
            if route == "bm25":
                hits = self._reader.search_keywords(snapshot, question, access_scope=access_scope, top_k=profile.bm25_top_k)
            else:
                encoder = self._text if route == "bge" else self._vision
                space, vector = (_encode_image_query(encoder, query_image_asset_id)
                                 if route == 'clip' and query_image_asset_id else _encode_query(encoder, question))
                space_id = space.space_id
                if route == "bge":
                    hits = self._reader.search_vector(snapshot, space, vector, access_scope=access_scope,
                        modality="text", top_k=profile.bge_top_k)
                else:
                    regions = self._reader.search_vector(snapshot, space, vector, access_scope=access_scope,
                        modality="image", top_k=profile.clip_top_k, chunk_kinds=("image", "table_image", "region_image"))
                    pages = self._reader.search_vector(snapshot, space, vector, access_scope=access_scope,
                        modality="image", top_k=profile.clip_top_k, chunk_kinds=("page_image",))
                    for pool, values in (("region", regions), ("page", pages)):
                        for rank, hit in enumerate(values, 1):
                            visual_positions[(hit.build_id, hit.chunk_id)] = (pool, rank)
                    hits = allocate_pools(regions, pages, profile.visual_region_k, profile.visual_page_k,
                        key=lambda h: (-h.score, h.build_id, h.chunk_id, h.asset_id or ""))
            unique = _unique(hits)
            if len(hits) > getattr(profile, route + "_top_k"):
                raise ValueError("Search output exceeded the requested route budget")
            if any(h.build_id not in builds or h.space_id != space_id for h in unique):
                raise ValueError("Search output escaped the snapshot or query space")
            rankings[route] = unique
            traces.append(RouteTrace(route, getattr(profile, route + "_top_k"), len(hits), len(unique), space_id,
                (perf_counter() - started) * 1000, "ok" if unique else "empty"))
        fused = weighted_rrf(rankings, profile)
        groups, chunks = {}, {}
        for build, identity, _, _ in fused:
            groups.setdefault(build, []).append(identity)
        owners = {b.build_id: b.doc_id for b in snapshot.builds}
        for build, identities in groups.items():
            records = self._reader.get_chunks(snapshot, build, tuple(identities), access_scope=access_scope)
            if tuple(c.chunk_id for c in records) != tuple(identities) or any(
                    c.build_id != build or c.doc_id != owners[build] for c in records):
                raise ValueError("Resolved chunks differ from the ranked snapshot identities")
            chunks.update({(build, c.chunk_id): c for c in records})
        candidates = []
        for build, identity, score, matches in fused:
            chunk = chunks[(build, identity)]
            matches = tuple(replace(m, pool=visual_positions[(build, identity)][0],
                pool_rank=visual_positions[(build, identity)][1]) if m.route == "clip" else m for m in matches)
            if any(m.route == "clip" and (m.asset_id not in chunk.asset_ids
                    or chunk.kind not in {"image", "region_image", "page_image", "table_image"}) for m in matches):
                raise ValueError("Visual hit must resolve to its actual image chunk")
            candidates.append(RetrievalCandidate(chunk, score, matches))
        return RetrievalResult(snapshot.snapshot_id, tuple(candidates), tuple(traces), profile)


class KeywordRetriever:
    """明确的关键词降级路线，不伪造语义向量或模型评分。"""

    def __init__(self, reader: SnapshotReader, *, profile: RetrievalProfile = RetrievalProfile()):
        """绑定同一快照读取器与候选预算。"""
        self._reader, self._profile = reader, profile

    def retrieve(self, question, snapshot, *, access_scope, query_image_asset_id=None):
        """仅执行真实BM25，返回原块和skipped语义路线轨迹。"""
        started = perf_counter()
        hits = self._reader.search_keywords(snapshot, question, access_scope=access_scope,
                                            top_k=self._profile.bm25_top_k)
        candidates = []
        for build, identity, score, matches in weighted_rrf({'bm25': hits}, self._profile):
            chunk = self._reader.get_chunks(snapshot, build, (identity,), access_scope=access_scope)[0]
            candidates.append(RetrievalCandidate(chunk, score, matches))
        traces = (RouteTrace('bm25', self._profile.bm25_top_k, len(hits), len(hits), None,
                             (perf_counter() - started) * 1000, 'ok' if hits else 'empty'),) + tuple(
            RouteTrace(route, getattr(self._profile, route + '_top_k'), 0, 0, None, 0., 'skipped')
            for route in ('bge', 'clip'))
        return RetrievalResult(snapshot.snapshot_id, tuple(candidates), traces, self._profile)
