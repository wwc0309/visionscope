"""按页协调PDF的区域识别、转录、图文表示及完整文档交付。

业务流程使用公共端口，不初始化供应商模型；原页面及区域材料持续
保留，技术错误、识别不确定和未编码范围分别记录，不发布活动索引。
"""

import logging
from dataclasses import replace
from typing import Callable, Mapping, Tuple

from visionscope.domain.documents import (
    BuildContext, SourceFile, PageRecord, RegionRecord, RegionQuality, RegionTranscription, StoredAsset,
)
from visionscope.domain.evidence import DocumentSourceRef
from visionscope.domain.ports import LayoutDetector, NativeTableReader, VisualTableReader, RegionOCR, SourceAssetStore
from visionscope.domain.prepared import PreparedDocument, PreparationIssue, RegionAssociation
from visionscope.domain.tables import TableSchemaConfig
from visionscope.ingestion.preparer import PdfPagePreparer, prepare_page_regions
from visionscope.ingestion.reading_order import organize_page_regions
from visionscope.ingestion.transcription import prepare_region_transcription, select_transcription_text
from visionscope.ingestion.tables import prepare_table_region, suggest_table_continuations
from visionscope.ingestion.text_chunking import prepare_page_prose, chunk_text_region
from visionscope.ingestion.visuals import associate_page_captions, prepare_visual_region


_LOGGER = logging.getLogger(__name__)


def _reference(page: PageRecord, region: RegionRecord) -> DocumentSourceRef:
    """返回原区域位置，不将字符范围伪装成词级坐标。"""
    return DocumentSourceRef(page.doc_id, page.build_id, page.page_id, page.page_number,
                             region.bbox_norm, region.region_id)


def _structured_ancestor(region: RegionRecord, by_id: Mapping[str, RegionRecord]) -> bool:
    """判断几何父链是否含表/图，循环或缺失父节点明确报错。"""
    seen, parent = {region.region_id}, region.parent_region_id
    while parent is not None:
        if parent in seen or parent not in by_id:
            raise ValueError("Invalid region hierarchy")
        seen.add(parent)
        if by_id[parent].region_type in {"table", "figure"}:
            return True
        parent = by_id[parent].parent_region_id
    return False


class DocumentPreparer:
    """将已登记PDF准备成同构建、可校验的图文知识材料。"""

    def __init__(
        self, page_preparer: PdfPagePreparer, detector: LayoutDetector, *,
        cropper: Callable[[PageRecord, Tuple[float, float, float, float]], StoredAsset],
        assets: SourceAssetStore, ocr: RegionOCR | None,
        native_tables: NativeTableReader | None, visual_tables: VisualTableReader | None,
        count_tokens: Callable[[str], int], tokenizer_profile: str,
        max_tokens: int = 480, overlap_tokens: int = 60, max_table_rows: int = 20,
    ) -> None:
        """注入页面/模型/资源端口与编码预算，不在此加载模型。

        Args:
            page_preparer: PDF读取、页图及原生质量准备组件。
            detector: 页图版面检测端口。
            cropper: 绑定资源存储的区域裁图函数。
            assets: 校验资源清单的同一资产存储。
            ocr: 可选区域OCR，缺失时保留文字未知原因。
            native_tables: 可选原生表格结构端口。
            visual_tables: 可选截图结构端口。
            count_tokens: 实际文本编码器的完整输入计数函数。
            tokenizer_profile: tokenizer及特殊token规则身份。
            max_tokens: 每个文字表示的完整预算。
            overlap_tokens: 正文重叠上限。
            max_table_rows: 表格行组上限。

        Raises:
            ValueError: 预算或计数配置无效。
        """
        if (type(max_tokens) is not int or max_tokens < 1 or type(overlap_tokens) is not int
                or not 0 <= overlap_tokens < max_tokens or type(max_table_rows) is not int or max_table_rows < 1
                or not callable(count_tokens) or not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip()):
            raise ValueError("Invalid document preparation budget or tokenizer")
        self._pages, self._detector, self._cropper, self._assets = page_preparer, detector, cropper, assets
        self._ocr, self._native_tables, self._visual_tables = ocr, native_tables, visual_tables
        self._count, self._profile = count_tokens, tokenizer_profile
        self._max_tokens, self._overlap, self._max_rows = max_tokens, overlap_tokens, max_table_rows

    def prepare(
        self, source: SourceFile, context: BuildContext, *,
        heading_levels: Mapping[str, int] | None = None,
        table_configs: Mapping[str, Mapping[str, TableSchemaConfig]] | None = None,
    ) -> PreparedDocument:
        """准备PDF全部页面并校验来源与资源，返回未发布材料。

        Args:
            source: 已登记原文件。
            context: 同构建解析与索引配置。
            heading_levels: 有依据的标题region_id到层级映射，缺省只继承最近标题。
            table_configs: table区域ID到按grid_id配置的映射。

        Returns:
            页面/区域/转录/规范表/检索块/关系及问题清单。每页均有
            原页图入口；局部检测或OCR失败时保留degraded及原材料。

        Raises:
            ValueError: 原PDF无法准备、配置/计数器错误、来源校验失败。
            OSError: 源文件或资源不可访问。
        """
        levels, configs = dict(heading_levels or {}), dict(table_configs or {})
        if any(not isinstance(k, str) or type(v) is not int or not 1 <= v <= 8 for k, v in levels.items()):
            raise ValueError("Heading levels must map region identities to integers from 1 to 8")
        pages = self._pages.prepare_pages(source, context)
        regions, chunks, tables, grids, links, problems = [], [], [], [], [], []
        transcripts, title_sources, heading_stack = {}, {}, []
        known_titles, known_tables = set(), set()

        def issue(code, stage, page, region=None, *, severity="warning", detail="", source_range=None, table_id=None, error=None):
            problems.append(PreparationIssue(code, stage, "error" if error is not None else severity,
                page.page_id, region.region_id if region else None,
                detail or (type(error).__name__ if error is not None else code), source_range, table_id))
            if error is not None:
                _LOGGER.debug("Preparation issue %s at %s page=%s", code, stage, page.page_id,
                              exc_info=(type(error), error, error.__traceback__))

        for page in pages:
            extra_regions = []
            page_region = RegionRecord(f"{page.page_id}:page-image", page.page_id, "page", (0., 0., 1., 1.),
                None, "", page.page_asset_id, ("page_image",), RegionQuality(None, ()), (), "page_image",
                (0., 0., float(page.image_width), float(page.image_height)))
            failed_layout = False
            try:
                current = list(prepare_page_regions(page, detector=self._detector, cropper=self._cropper))
            except (ValueError, OSError, RuntimeError) as error:
                current, failed_layout = [], True
                issue("layout_failed", "layout", page, error=error)
            if not current:
                if not failed_layout:
                    issue("layout_empty", "layout", page)
                page_region = replace(page_region, text=page.native_text,
                    native_block_indices=tuple(range(len(page.text_blocks))),
                    quality=RegionQuality(None, page.quality.block_qualities, "review", ("layout_unavailable",)))
                current = [page_region]
            else:
                # 模型漏检的原生文字块仍有来源，不因版面没有对应区域而消失。
                used = {index for r in current for index in r.native_block_indices}
                detected = tuple(current)
                for index, block in enumerate(page.text_blocks):
                    if index in used:
                        continue
                    try:
                        asset = self._cropper(page, block.bbox_norm)
                    except (ValueError, OSError, RuntimeError) as error:
                        issue("native_region_crop_failed", "layout", page, error=error)
                        continue
                    a = block.bbox_norm
                    crosses = any(min(a[2], r.bbox_norm[2]) > max(a[0], r.bbox_norm[0])
                                  and min(a[3], r.bbox_norm[3]) > max(a[1], r.bbox_norm[1]) for r in detected)
                    recovered = RegionRecord(f"{page.page_id}:native:{index}", page.page_id,
                        "native_fallback" if crosses else "text", block.bbox_norm,
                        None, block.text, asset.asset_id, ("native_block_fallback",),
                        RegionQuality(None, (page.quality.block_qualities[index],)), (index,), "native_block_fallback",
                        (block.bbox_norm[0] * page.image_width, block.bbox_norm[1] * page.image_height,
                         block.bbox_norm[2] * page.image_width, block.bbox_norm[3] * page.image_height))
                    (extra_regions if crosses else current).append(recovered)
                    issue("native_block_not_detected", "layout", page, recovered)
            try:
                current = list(organize_page_regions(page, current))
            except ValueError as error:
                issue("reading_order_failed", "layout", page, error=error)
                current = [replace(r, order_index=None, parent_region_id=None,
                    quality=replace(r.quality, reading_order_status="review", reading_order_reasons=("reading_order_failed",))) for r in current]
            if len(current) == 1 and current[0].region_type == "page":
                current = [replace(current[0], order_index=None,
                    quality=replace(current[0].quality, reading_order_status="review", reading_order_reasons=("layout_unavailable",)))]
            # 跨版面原生块仅作恢复材料，不参与正常区域的阅读序/标题推定。
            current.extend(extra_regions)
            by_id = {r.region_id: r for r in current}
            page_links = associate_page_captions(page, current)
            links.extend(page_links)
            for association in page_links:
                if association.status == "ambiguous":
                    issue("caption_association_ambiguous", "layout", page, by_id[association.source_region_id])

            # 表格自行决定原生/视觉和OCR，只在此收集结果，避免再次识别。
            for region in (r for r in current if r.region_type == "table"):
                known_tables.add(region.region_id)
                result = prepare_table_region(source, page, region, native_reader=self._native_tables,
                    visual_reader=self._visual_tables, ocr=self._ocr, count_tokens=self._count,
                    tokenizer_profile=self._profile, max_tokens=self._max_tokens, max_rows=self._max_rows,
                    table_configs=configs.get(region.region_id))
                tables.extend(result.tables)
                chunks.extend(result.chunks)
                grids.extend(result.candidate_grids)
                if result.transcription is not None:
                    transcripts[region.region_id] = result.transcription
                for problem in result.issues:
                    if problem.code != "table_row_budget_exceeded":
                        issue(problem.code, "table", page, region, severity=problem.severity, detail=problem.detail)
                for tid, start, end in result.skipped_ranges:
                    issue("table_row_budget_exceeded", "table", page, region, source_range=(start, end), table_id=tid)

            def obtain(region: RegionRecord) -> RegionTranscription:
                """优先复用父区域实际OCR行，否则按本区原生质量决定识别。"""
                parent, visited = region.parent_region_id, set()
                while parent is not None:
                    if parent in visited or parent not in by_id:
                        raise ValueError("Invalid OCR source hierarchy")
                    visited.add(parent)
                    original = transcripts.get(parent)
                    if original is not None and original.ocr_lines:
                        chosen = []
                        for line in original.ocr_lines:
                            a, b = region.bbox_norm, line.bbox_norm
                            area = (b[2] - b[0]) * (b[3] - b[1])
                            overlap = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
                            if area > 0 and overlap / area >= 0.8:
                                chosen.append(line)
                        if chosen:
                            selected = select_transcription_text(region.text, region.quality.native_block_qualities, tuple(chosen))
                            links.append(RegionAssociation(parent, region.region_id, "ocr_from", "derived", ("parent_ocr_lines_within_region",)))
                            return RegionTranscription(region.region_id, selected.status, region.text, tuple(chosen),
                                selected.selected_text, selected.selected_source, selected.low_confidence_line_indices,
                                selected.reason_codes + ("ocr_reused_from_parent",))
                    parent = by_id[parent].parent_region_id
                delegated = region.region_type == "text" and _structured_ancestor(region, by_id)
                try:
                    result = prepare_region_transcription(page, region, ocr=None if delegated else self._ocr,
                        force_ocr=region.region_type in {"figure", "unknown", "page"})
                    if delegated:
                        result = replace(result, reason_codes=tuple(c for c in result.reason_codes if c != "ocr_unavailable") + ("ocr_delegated_to_structure",))
                    if "ocr_unavailable" in result.reason_codes:
                        issue("ocr_unavailable", "ocr", page, region)
                    return result
                except (ValueError, OSError, RuntimeError) as error:
                    issue("ocr_failed", "ocr", page, region, error=error)
                    return prepare_region_transcription(page, region, ocr=None)

            figures = sorted((r for r in current if r.region_type == "figure"),
                key=lambda r: -((r.bbox_norm[2] - r.bbox_norm[0]) * (r.bbox_norm[3] - r.bbox_norm[1])))
            remaining = [r for r in current if r.region_type not in {"table", "figure"}]
            for region in figures + remaining:
                transcripts[region.region_id] = obtain(region)

            # 未提供层级时仅继承最近标题；有顺序歧义时不猜全页标题归属。
            paths = {}
            if any(r.order_index is None for r in current if r.region_type != "native_fallback"):
                heading_stack = []
                if any(r.region_type == "title" for r in current):
                    issue("title_order_unresolved", "titles", page)
            for region in current:
                if region.region_type == "native_fallback":
                    paths[region.region_id], title_sources[region.region_id] = (), ()
                    continue
                paths[region.region_id] = tuple(item[1] for item in heading_stack)
                title_sources[region.region_id] = tuple(item[2] for item in heading_stack)
                if region.region_type != "title":
                    continue
                known_titles.add(region.region_id)
                if region.order_index is None or _structured_ancestor(region, by_id):
                    continue
                selected = transcripts[region.region_id].selected_text
                if not selected:
                    heading_stack = []
                    issue("title_text_unavailable", "titles", page, region)
                    continue
                level = levels.get(region.region_id, 1)
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                if level > 1 and (not heading_stack or heading_stack[-1][0] != level - 1):
                    issue("heading_level_gap", "titles", page, region)
                    heading_stack = []
                heading_stack.append((level, " ".join(selected.split()), _reference(page, region)))

            page_transcripts = {r.region_id: transcripts[r.region_id] for r in current if r.region_id in transcripts}
            prose = prepare_page_prose(page, current, count_tokens=self._count, tokenizer_profile=self._profile,
                transcriptions=page_transcripts, title_paths=paths, max_tokens=self._max_tokens, overlap_tokens=self._overlap)
            chunks.extend(prose.chunks)
            fallback = set()
            for rid, result in prose.region_results:
                if result.status not in {"chunked", "empty"}:
                    issue("prose_" + result.status, "prose", page, by_id[rid], detail=",".join(result.issues))
                if result.status != "chunked" and "duplicate_source_region" not in result.issues:
                    fallback.add(rid)
                for start, end in result.unrepresented_ranges:
                    issue("prose_range_not_encoded", "prose", page, by_id[rid], source_range=(start, end))
            for duplicate, retained in prose.duplicate_links:
                links.append(RegionAssociation(duplicate, retained, "duplicate_of", "derived", ("same_source_text_and_title_context",)))
            for region in current:
                if region.region_type in {"title", "caption"}:
                    auxiliary = chunk_text_region(page, replace(region, region_type="text"),
                        count_tokens=self._count, tokenizer_profile=self._profile, transcription=transcripts[region.region_id],
                        title_path=paths[region.region_id], max_tokens=self._max_tokens, overlap_tokens=self._overlap)
                    chunks.extend(replace(chunk, kind=region.region_type) for chunk in auxiliary.chunks)
                    if auxiliary.status != "chunked":
                        fallback.add(region.region_id)
                        issue("auxiliary_" + auxiliary.status, "prose", page, region)
                    for start, end in auxiliary.unrepresented_ranges:
                        issue("auxiliary_range_not_encoded", "prose", page, region, source_range=(start, end))
                elif region.region_type not in {"table", "text"}:
                    fallback.add(region.region_id)
            for region in current:
                if region.region_id not in fallback:
                    continue
                captions = [by_id[link.source_region_id] for link in page_links
                            if link.target_region_id == region.region_id and link.status == "heuristic"]
                chunks.append(prepare_visual_region(page, region, count_tokens=self._count, tokenizer_profile=self._profile,
                    transcription=transcripts.get(region.region_id), captions=captions,
                    caption_transcriptions={c.region_id: transcripts[c.region_id] for c in captions},
                    title_path=paths.get(region.region_id, ()), max_tokens=self._max_tokens))
            if page_region.region_id not in by_id:
                # 完整页图独立进入视觉路径，覆盖版面未检出的纯图形/扫描区域。
                chunks.append(prepare_visual_region(page, page_region, count_tokens=self._count,
                    tokenizer_profile=self._profile, max_tokens=self._max_tokens))
                current.append(page_region)
            regions.extend(current)

        if levels.keys() - known_titles or configs.keys() - known_tables:
            raise ValueError("Explicit document configuration refers to unknown title/table regions")
        # 标题来源作为附加引用，不改动主体原文字符范围或文字内容。
        chunks = [replace(chunk, source_refs=tuple(dict.fromkeys(chunk.source_refs + title_sources.get(chunk.primary_region_id, ())))) for chunk in chunks]
        assets = tuple(dict.fromkeys([source.asset_id] + [p.page_asset_id for p in pages]
                                    + [r.asset_id for r in regions] + [a for c in chunks for a in c.asset_ids]))
        quality = {p.code for p in problems}
        quality.update(q for c in chunks for q in c.quality)
        document = PreparedDocument(source, context, tuple(pages), tuple(regions),
            tuple(transcripts[r.region_id] for r in regions if r.region_id in transcripts), tuple(tables), tuple(chunks),
            assets, tuple(links), tuple(title_sources.items()), tuple(grids), suggest_table_continuations(tables),
            tuple(problems), tuple(sorted(quality)), "degraded" if any(p.severity == "error" for p in problems) else "succeeded")
        validate_prepared_document(document, assets=self._assets)
        return document


def validate_prepared_document(document: PreparedDocument, *, assets: SourceAssetStore) -> None:
    """校验同构建身份、引用闭合和资源存在性，不写入索引。

    Args:
        document: 准备完成的材料。
        assets: 通过get_path验证资源存在的存储端口。

    Raises:
        ValueError: 身份、来源、字符范围或清单不一致。
        OSError: 清单中的资源不存在或不可访问。
    """
    source = document.source
    if source.build_id != document.context.build_id:
        raise ValueError("Prepared source and context builds do not match")
    pages = {p.page_id: p for p in document.pages}
    if not pages:
        raise ValueError("Prepared document must contain at least one page")
    regions = {r.region_id: r for r in document.regions}
    tables = {t.table_id: t for t in document.tables}
    chunks = {c.chunk_id: c for c in document.chunks}
    transcripts = {t.region_id: t for t in document.transcriptions}
    if (len(pages) != len(document.pages) or len(regions) != len(document.regions)
            or len(tables) != len(document.tables) or len(chunks) != len(document.chunks)
            or len(transcripts) != len(document.transcriptions)):
        raise ValueError("Prepared identities must be unique")
    manifest = set(document.assets)
    if len(manifest) != len(document.assets):
        raise ValueError("Prepared resource manifest must be unique")
    if source.asset_id not in manifest or any(p.page_asset_id not in manifest for p in pages.values()):
        raise ValueError("Prepared manifest is missing source/page assets")
    for page in pages.values():
        if (page.doc_id, page.build_id) != (source.doc_id, source.build_id):
            raise ValueError("Page belongs to another document build")
    for region in regions.values():
        if region.page_id not in pages or region.asset_id not in manifest:
            raise ValueError("Region source or asset is missing")
        if region.parent_region_id is not None and region.parent_region_id not in regions:
            raise ValueError("Region parent is missing")
        if region.parent_region_id is not None and regions[region.parent_region_id].page_id != region.page_id:
            raise ValueError("Region parent belongs to another page")
    if transcripts.keys() - regions.keys():
        raise ValueError("Transcription source region is missing")
    cell_maps = {tid: {c.cell_id: c for c in table.cells} for tid, table in tables.items()}

    def validate_ref(ref: DocumentSourceRef) -> None:
        """校验文档/页/区域/表/格引用在本交付中闭合。"""
        if ((ref.doc_id, ref.build_id) != (source.doc_id, source.build_id) or ref.page_id not in pages
                or ref.page_number != pages[ref.page_id].page_number or ref.region_id not in regions
                or regions[ref.region_id].page_id != ref.page_id):
            raise ValueError("Reference is not closed within the document")
        if ref.table_id is not None and ref.table_id not in tables:
            raise ValueError("Referenced table is missing")
        if ref.cell_id is not None and (ref.table_id is None or ref.cell_id not in cell_maps[ref.table_id]):
            raise ValueError("Referenced cell is missing")

    for table in tables.values():
        if ((table.doc_id, table.build_id) != (source.doc_id, source.build_id)
                or set(table.page_ids) - pages.keys() or set(table.region_refs) - regions.keys()
                or set(table.crop_asset_ids) - manifest or len(cell_maps[table.table_id]) != len(table.cells)):
            raise ValueError("Table source identities or assets are invalid")
        for cell in table.cells:
            if cell.table_id != table.table_id or not cell.source_refs:
                raise ValueError("Cell owner or sources are invalid")
            for ref in cell.source_refs:
                validate_ref(ref)
                if ref.table_id != table.table_id or ref.cell_id != cell.cell_id:
                    raise ValueError("Cell source identity does not match")
    for chunk in chunks.values():
        if (chunk.doc_id, chunk.build_id) != (source.doc_id, source.build_id) or chunk.page_id not in pages:
            raise ValueError("Chunk belongs to another document build")
        if set(chunk.asset_ids) - manifest or not chunk.source_refs:
            raise ValueError("Chunk assets or references are missing")
        if chunk.parent_table_id is not None and chunk.parent_table_id not in tables:
            raise ValueError("Chunk table source is missing")
        if chunk.primary_region_id is not None and chunk.primary_region_id not in regions:
            raise ValueError("Chunk primary region is missing")
        if chunk.primary_region_id is not None and regions[chunk.primary_region_id].page_id != chunk.page_id:
            raise ValueError("Chunk primary region belongs to another page")
        for ref in chunk.source_refs:
            validate_ref(ref)
        if chunk.text_range is not None:
            rid = chunk.primary_region_id
            if rid is None:
                raise ValueError("Text range requires a primary region")
            original = transcripts[rid].selected_text if rid in transcripts else regions[rid].text
            start, end = chunk.text_range
            if original is None or not 0 <= start < end <= len(original):
                raise ValueError("Chunk character range is outside selected text")
    for association in document.associations:
        if association.source_region_id not in regions or association.target_region_id not in regions:
            raise ValueError("Association source is missing")
        if regions[association.source_region_id].page_id != regions[association.target_region_id].page_id:
            raise ValueError("Region association crosses pages")
    for rid, refs in document.title_sources:
        if rid not in regions:
            raise ValueError("Title context target is missing")
        for ref in refs:
            validate_ref(ref)
    if len({g.grid_id for g in document.candidate_grids}) != len(document.candidate_grids):
        raise ValueError("Candidate grid identities must be unique")
    for grid in document.candidate_grids:
        if (grid.region_id not in regions or grid.page_id != regions[grid.region_id].page_id
                or grid.asset_id not in manifest):
            raise ValueError("Candidate grid source is missing")
    for relation in document.continuations:
        if relation.previous_table_id not in tables or relation.next_table_id not in tables:
            raise ValueError("Continuation table source is missing")
    for asset in document.assets:
        assets.get_path(asset)
