"""固定查询可见的文档构建并提供受限读取。

接收文档选择与访问范围，输出快照及对应知识记录。
所有读取沿用固定构建身份，不随查询期间的上传切换版本。"""

from pathlib import Path
from typing import Tuple

from visionscope.domain.embeddings import EncodingSpace
from visionscope.domain.evidence import EvidenceChunk, RelatedChunks, DocumentSourceRef
from visionscope.domain.indexes import IndexHit
from visionscope.domain.knowledge import KnowledgeSnapshot
from visionscope.domain.ports import BuildIndexStore, PreparedStore, PublicationStore, SourceAssetStore
from visionscope.domain.tables import TableRecord


class SnapshotReader:
    """以已登记快照及当前权限读取材料和索引，拒绝客户端伪造视图。"""

    def __init__(self, publications: PublicationStore, prepared: PreparedStore,
                 indexes: BuildIndexStore, assets: SourceAssetStore) -> None:
        """注入同一知识库的发布、材料、索引及资源端口。"""
        self._publications, self._prepared = publications, prepared
        self._indexes, self._assets = indexes, assets

    def open_snapshot(self, doc_ids: Tuple[str, ...], *, access_scope: Tuple[str, ...]) -> KnowledgeSnapshot:
        """固定明确文档的活动构建；权限由可信应用提供，空范围保持空。"""
        return self._publications.open_snapshot(doc_ids, access_scope=access_scope)

    def validate_snapshot(self, snapshot: KnowledgeSnapshot, access_scope: Tuple[str, ...], build_id: str | None = None) -> Tuple[str, ...]:
        """重检权限与持久快照清单，返回获准的固定构建集合。"""
        stored = self._publications.get_snapshot(snapshot.snapshot_id, access_scope=access_scope)
        if stored != snapshot:
            raise ValueError("Snapshot differs from its registered manifest")
        builds = tuple(b.build_id for b in stored.builds)
        if build_id is not None and build_id not in builds:
            raise PermissionError("Build is outside this snapshot")
        return builds

    def get_chunks(self, snapshot: KnowledgeSnapshot, build_id: str, chunk_ids: Tuple[str, ...],
                   *, access_scope: Tuple[str, ...]) -> Tuple[EvidenceChunk, ...]:
        """读取快照内指定构建的块，顺序及缺项语义沿用材料端口。"""
        self.validate_snapshot(snapshot, access_scope, build_id)
        return self._prepared.get_chunks(build_id, chunk_ids)

    def get_table(self, snapshot: KnowledgeSnapshot, build_id: str, table_id: str,
                  *, access_scope: Tuple[str, ...]) -> TableRecord:
        """读取同快照的完整规范表，不取更新后的活动表替换原操作数。"""
        self.validate_snapshot(snapshot, access_scope, build_id)
        return self._prepared.get_table(build_id, table_id)

    def related_table_chunks(self, snapshot: KnowledgeSnapshot, anchor: EvidenceChunk,
                             *, access_scope: Tuple[str, ...]) -> RelatedChunks:
        """按同一父表及真实连续行边界读取邻组/截图，不猜续表。

        Args:
            snapshot: 已登记的固定查询视图。
            anchor: 已召回的原块，须与持久材料完全一致。
            access_scope: 应用层提供的当前访问权限。

        Returns:
            最多前/后各一组及一张表图；歧义或无选择器保留原因。

        Raises:
            PermissionError: 锚点不在快照/权限内。
            ValueError: 锚点被修改或父表/行范围不合法。
            KeyError: 原块不存在。
        """
        self.validate_snapshot(snapshot, access_scope, anchor.build_id)
        document = self._prepared.load(anchor.build_id)
        chunks = {c.chunk_id: c for c in document.chunks}
        if anchor.chunk_id not in chunks:
            raise KeyError("Anchor chunk is missing")
        if chunks[anchor.chunk_id] != anchor:
            raise ValueError("Anchor differs from persisted evidence")
        if anchor.kind not in {"table_rows", "table_image"} or anchor.parent_table_id is None:
            return RelatedChunks(anchor, (), ("not_table_anchor",))
        table = next(t for t in document.tables if t.table_id == anchor.parent_table_id)
        items, issues = [], []
        siblings = tuple(c for c in document.chunks if c.parent_table_id == table.table_id)
        if anchor.kind == "table_rows":
            rows = tuple(c for c in siblings if c.kind == "table_rows")
            for row in rows:
                bounds = row.row_range
                if (not isinstance(bounds, tuple) or len(bounds) != 2 or any(type(v) is not int for v in bounds)
                        or not table.header_row_count <= bounds[0] < bounds[1] <= table.row_count):
                    raise ValueError("Related row group has an invalid table range")
            start, end = anchor.row_range
            for name, candidates in (
                ("previous_row_group", [c for c in rows if c.chunk_id != anchor.chunk_id and c.row_range[1] == start]),
                ("next_row_group", [c for c in rows if c.chunk_id != anchor.chunk_id and c.row_range[0] == end]),
            ):
                if len(candidates) == 1:
                    items.append((candidates[0], name))
                elif candidates:
                    issues.append("ambiguous_" + name)
            if any(c.chunk_id != anchor.chunk_id and c.row_range[0] < end and c.row_range[1] > start for c in rows):
                issues.append("overlapping_row_groups")
        else:
            issues.append("table_image_requires_row_selector")
        images = [c for c in siblings if c.kind == "table_image" and c.chunk_id != anchor.chunk_id]
        if len(images) == 1:
            if not images[0].asset_ids or set(images[0].asset_ids) - set(table.crop_asset_ids):
                raise ValueError("Related table image differs from the parent table assets")
            items.append((images[0], "same_table_image"))
        elif len(images) > 1:
            issues.append("ambiguous_table_image")
        return RelatedChunks(anchor, tuple(items), tuple(issues))

    def search_keywords(self, snapshot: KnowledgeSnapshot, query: str, *,
                        access_scope: Tuple[str, ...], top_k: int) -> Tuple[IndexHit, ...]:
        """按已登记快照及当前权限执行关键词搜索，不扩大查询范围。"""
        builds = self.validate_snapshot(snapshot, access_scope)
        return self._indexes.search_keywords(builds, query, top_k=top_k)

    def search_vector(self, snapshot: KnowledgeSnapshot, space: EncodingSpace, vector: Tuple[float, ...],
                      *, access_scope: Tuple[str, ...], modality: str, top_k: int,
                      chunk_kinds: Tuple[str, ...] | None = None) -> Tuple[IndexHit, ...]:
        """在快照内搜索兼容空间的向量，返回候选交后续融合。"""
        builds = self.validate_snapshot(snapshot, access_scope)
        return self._indexes.search_vector(builds, space, vector, modality=modality, top_k=top_k, chunk_kinds=chunk_kinds)

    def resolve_asset(self, snapshot: KnowledgeSnapshot, asset_id: str, *, access_scope: Tuple[str, ...]) -> Path:
        """校验资源属于快照材料后返回内部路径，不直接形成公开下载地址。

        Args:
            snapshot: 已登记的固定查询视图。
            asset_id: 原文件、页图或区域截图资源身份。
            access_scope: 应用层传入的当前权限集合。

        Returns:
            获准读取的本地路径，API下载响应另由来源服务组织。

        Raises:
            PermissionError: 资源不属于当前快照。
            OSError: 获准资源缺失。
        """
        builds = self.validate_snapshot(snapshot, access_scope)
        for build in builds:
            if asset_id in self._prepared.load(build).assets:
                return self._assets.get_path(asset_id)
        raise PermissionError("Asset is outside this snapshot")

    def image_sources(self, snapshot: KnowledgeSnapshot, asset_id: str, *,
                      access_scope: Tuple[str, ...]) -> Tuple[DocumentSourceRef, ...]:
        """确认资源为获准快照内页/区域图并返回来源，原PDF不能作为图片。

        无检索块引用的页图仍以整页位置登记来源，例如空白页或保底页。
        资源文件不可读时保留存储异常，不将技术失败解释成材料缺失。
        """
        builds = self.validate_snapshot(snapshot, access_scope)
        sources = []
        for build in builds:
            document = self._prepared.load(build)
            pages = {p.page_id: p for p in document.pages}
            allowed = {p.page_asset_id for p in document.pages} | {r.asset_id for r in document.regions}
            if asset_id not in allowed:
                continue
            local_sources = []
            for chunk in document.chunks:
                if asset_id in chunk.asset_ids:
                    local_sources.extend(chunk.source_refs)
            if not local_sources:
                for region in document.regions:
                    if region.asset_id == asset_id:
                        page = pages[region.page_id]
                        local_sources.append(DocumentSourceRef(document.source.doc_id, build,
                            page.page_id, page.page_number, region.bbox_norm, region.region_id))
                for page in document.pages:
                    if page.page_asset_id == asset_id:
                        local_sources.append(DocumentSourceRef(document.source.doc_id, build,
                            page.page_id, page.page_number, (0., 0., 1., 1.)))
            self._assets.get_path(asset_id)
            sources.extend(local_sources)
        if not sources:
            raise PermissionError("Image is outside the snapshot page/region resources")
        return tuple(dict.fromkeys(sources))
