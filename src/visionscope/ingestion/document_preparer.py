"""按页协调PDF及图片的区域识别、转录、图文表示及完整文档交付。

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
from visionscope.domain.ports import LayoutDetector, NativeTableReader, VisualTableReader, RegionOCR, SourceAssetStore, PagePreparer
from visionscope.domain.prepared import PreparedDocument, PreparationIssue, RegionAssociation
from visionscope.domain.validation import validate_prepared_structure
from visionscope.domain.tables import TableSchemaConfig
from visionscope.ingestion.preparer import prepare_page_regions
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
    """将已登记PDF或图片准备成同构建、可校验的图文知识材料。"""

    def __init__(
        self, page_preparer: PagePreparer, detector: LayoutDetector, *,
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
        """准备源文件全部页面并校验来源与资源，返回未发布材料。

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
    """校验准备材料与资源存在性，不写索引。

    Args:
        document: 完整准备交付。
        assets: 通过get_path确认资源存在的存储端口。

    Raises:
        ValueError: 身份、引用或范围不一致。
        OSError: 资源不存在或不可访问。
    """
    validate_prepared_structure(document)
    for asset in document.assets:
        assets.get_path(asset)
