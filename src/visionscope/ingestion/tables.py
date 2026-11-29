"""恢复并规范化文档表格的行列、跨格和表头关系。

接收解析器的表格结构与区域来源，输出规范表格和质量信息。
保留截图及不确定格值，查询时的查值和计算由表格工具负责。
"""

import logging
import re
from dataclasses import replace
from typing import Callable, Mapping, Sequence, Tuple

from visionscope.domain.documents import NativeTableGrid, PageRecord, RegionRecord, RegionTranscription, SourceFile, TableGrid
from visionscope.domain.ports import NativeTableReader, VisualTableReader, RegionOCR
from visionscope.domain.tables import (
    TableRecord, TableSchemaConfig, TablePreparationIssue, TablePreparationResult, TableContinuationCandidate,
)
from visionscope.ingestion.chunking import prepare_table_chunks, chunk_table_image
from visionscope.ingestion.quality import assess_native_text
from visionscope.ingestion.table_normalization import build_table_record
from visionscope.ingestion.transcription import transcribe_region


_LOGGER = logging.getLogger(__name__)


def prepare_native_table_grids(
    source: SourceFile, page: PageRecord, region: RegionRecord, *,
    reader: NativeTableReader, max_grid_slots: int = 5000,
) -> Tuple[NativeTableGrid, ...]:
    """提取原生表格并检查跨格范围与网格覆盖。

    Args:
        source: 已登记PDF来源。
        page: 对应页面。
        region: 带截图的表格区域。
        reader: 提供候选网格的原生结构读取器。
        max_grid_slots: 每表逻辑格数及物理单元格数量的校验上限。

    Returns:
        结构覆盖完整为parsed，存在缺格或重叠为partial，保留原始单元格。
        未找到原生网格时为空，区域截图继续保留供视觉结构恢复。

    Raises:
        ValueError: 来源、区域或网格标识/尺寸无效。
        OSError: 原文件读取失败。
    """
    if type(max_grid_slots) is not int or max_grid_slots < 1:
        raise ValueError("max_grid_slots must be a positive integer")
    if (source.doc_id, source.build_id) != (page.doc_id, page.build_id) or region.page_id != page.page_id:
        raise ValueError("Table source, page and region must belong to the same build")
    if region.region_type != "table":
        raise ValueError("Table preparation requires a table region")
    result = []
    seen = set()
    for grid in reader.extract(source, page, region):
        if grid.page_id != page.page_id or grid.region_id != region.region_id or grid.grid_id in seen:
            raise ValueError("Table grid source or identity is invalid")
        seen.add(grid.grid_id)
        result.append(validate_table_grid(grid, max_grid_slots=max_grid_slots))
    return tuple(result)


def validate_table_grid(grid: TableGrid, *, max_grid_slots: int = 5000) -> TableGrid:
    """检查任一后端网格的格数、跨格范围、覆盖和重叠。

    Args:
        grid: 原生或视觉结构候选。
        max_grid_slots: 逻辑格数和物理单元格数量上限。

    Returns:
        保留原始材料并标记parsed或partial的网格。

    Raises:
        ValueError: 配置、尺寸、整数类型或数量上限无效。
    """
    if type(max_grid_slots) is not int or max_grid_slots < 1:
        raise ValueError("max_grid_slots must be a positive integer")
    if type(grid.row_count) is not int or type(grid.col_count) is not int or min(grid.row_count, grid.col_count) < 1:
        raise ValueError("Table grid dimensions must be positive integers")
    if grid.row_count * grid.col_count > max_grid_slots or len(grid.cells) > max_grid_slots:
        raise ValueError("Table grid exceeds the configured size limit")
    informational = {"table_touches_region_boundary", "clipped_visual_cell"}
    warnings = set(grid.warnings) | (set(grid.issues) & informational)
    occupied, issues = set(), set(grid.issues) - informational
    for cell in grid.cells:
        if any(type(v) is not int for v in (cell.row_index, cell.col_index, cell.rowspan, cell.colspan)):
            raise ValueError("Cell positions and spans must be integers")
        if min(cell.row_index, cell.col_index) < 0 or min(cell.rowspan, cell.colspan) < 1:
            issues.add("invalid_cell_span")
            continue
        if cell.row_index + cell.rowspan > grid.row_count or cell.col_index + cell.colspan > grid.col_count:
            issues.add("cell_outside_grid")
            continue
        slots = {(r, c) for r in range(cell.row_index, cell.row_index + cell.rowspan)
                 for c in range(cell.col_index, cell.col_index + cell.colspan)}
        if occupied & slots:
            issues.add("overlapping_cells")
        occupied.update(slots)
    if len(occupied) != grid.row_count * grid.col_count:
        issues.add("uncovered_grid_positions")
    return replace(grid, parse_status="partial" if issues or any(c.issues for c in grid.cells) else "parsed",
                   issues=tuple(sorted(issues)), warnings=tuple(sorted(warnings)))


def prepare_visual_table_grid(
    page: PageRecord, region: RegionRecord, *, reader: VisualTableReader,
    max_grid_slots: int = 5000,
) -> TableGrid | None:
    """读取区域截图的视觉网格并应用共同结构检查。

    Args:
        page: 规范页面。
        region: 同页table区域。
        reader: 视觉结构识别适配器。
        max_grid_slots: 网格大小上限。

    Returns:
        已检查网格；无结构输出时为None，原截图继续由区域记录保留。

    Raises:
        ValueError: 配置、来源或网格无效。
        RuntimeError: 模型依赖、加载或推理失败。
        OSError: 截图读取失败。
    """
    if type(max_grid_slots) is not int or max_grid_slots < 1:
        raise ValueError("max_grid_slots must be a positive integer")
    if region.page_id != page.page_id or region.region_type != "table":
        raise ValueError("Visual table extraction requires a table region on this page")
    grid = reader.extract(page, region)
    if grid is None:
        return None
    if grid.page_id != page.page_id or grid.region_id != region.region_id:
        raise ValueError("Visual table grid source does not match")
    return validate_table_grid(grid, max_grid_slots=max_grid_slots)


def prepare_table_region(
    source: SourceFile, page: PageRecord, region: RegionRecord, *,
    native_reader: NativeTableReader | None, visual_reader: VisualTableReader | None,
    ocr: RegionOCR | None, count_tokens: Callable[[str], int], tokenizer_profile: str,
    transcription: RegionTranscription | None = None,
    table_configs: Mapping[str, TableSchemaConfig] | None = None,
    max_tokens: int = 480, max_rows: int = 20,
    min_ocr_confidence: float = 0.7, min_line_overlap_ratio: float = 0.8,
) -> TablePreparationResult:
    """统一准备一个已裁图表格区域，交付结构、检索块和阶段状态。

    Args:
        source: 与页面对应的已登记源文件。
        page: 规范页面，调用前已完成版面及区域截图。
        region: 同页table区域。
        native_reader: 可选原生PDF表线读取器，可靠时优先采用。
        visual_reader: 可选截图结构模型，原生无结构/单表不完整时尝试。
        ocr: 可选区域识别器，无转录且确需识别时只调用一次。
        count_tokens: 后续文本编码器的完整输入计数函数。
        tokenizer_profile: 计数器及特殊token规则的版本身份。
        transcription: 已有同区OCR，提供时直接复用。
        table_configs: 按选定grid_id提供的显式配置，不跨表套用。
        max_tokens: 每个行组/截图文字块的预算。
        max_rows: 每个行组块的数据行上限。
        min_ocr_confidence: 格内识别质量门槛。
        min_line_overlap_ratio: OCR行关联到单格的面积比例。

    Returns:
        每张表均保留一个视觉块，文本超限记录范围并保留其余块。
        没有可靠结构仍返回image_only表及原图入口。技术失败记录为
        error/degraded，不伪装成成功的空结构。只准备材料，不发布索引。

    Raises:
        ValueError: 调用来源、配置、计数器或显式配置范围无效。
        TypeError: 外部端口违反接口类型或出现其他编程错误。
    """
    if (source.doc_id, source.build_id) != (page.doc_id, page.build_id):
        raise ValueError("Table preparation must use the same document build")
    if region.page_id != page.page_id or region.region_type != "table":
        raise ValueError("Table preparation requires a table region on this page")
    if transcription is not None and transcription.region_id != region.region_id:
        raise ValueError("Existing transcription must belong to this region")
    if any(type(v) is not int or v < 1 for v in (max_tokens, max_rows)):
        raise ValueError("Chunk budgets must be positive integers")
    if not callable(count_tokens) or not isinstance(tokenizer_profile, str) or not tokenizer_profile.strip():
        raise ValueError("Tokenizer counter and profile are required")
    if type(min_ocr_confidence) not in (int, float) or not 0 <= min_ocr_confidence <= 1:
        raise ValueError("Invalid OCR confidence threshold")
    if type(min_line_overlap_ratio) not in (int, float) or not 0 < min_line_overlap_ratio <= 1:
        raise ValueError("Invalid OCR overlap threshold")
    configs = dict(table_configs or {})
    for key, config in configs.items():
        if not isinstance(key, str) or not key or not isinstance(config, TableSchemaConfig):
            raise ValueError("Table configuration must be keyed by grid identity")
        if config.header_row_count is not None and (type(config.header_row_count) is not int or config.header_row_count < 0):
            raise ValueError("Invalid explicit header range")
        if config.row_key_column is not None and (type(config.row_key_column) is not int or config.row_key_column < 0):
            raise ValueError("Invalid explicit row key")
        if len(dict(config.column_units)) != len(config.column_units) or any(
            type(c) is not int or c < 0 or not isinstance(u, str) or not u.strip() for c, u in config.column_units
        ):
            raise ValueError("Invalid explicit column units")
        if (config.title is not None and (not isinstance(config.title, str) or not config.title.strip())) or any(
            not isinstance(note, str) or not note.strip() for note in config.unit_notes
        ):
            raise ValueError("Invalid explicit table title or notes")
    problems, candidates = [], []

    def issue(code: str, stage: str, *, error: Exception | None = None,
              grid_id: str | None = None, detail: str = "", severity: str = "warning") -> None:
        """记录阶段问题，错误诊断只保留类型，不对外暴露SDK路径。"""
        problems.append(TablePreparationIssue(code, stage, "error" if error is not None else severity,
            grid_id, detail or (type(error).__name__ if error is not None else code)))
        if error is not None:
            _LOGGER.debug("Table preparation issue %s at %s, region=%s grid=%s", code, stage,
                          region.region_id, grid_id, exc_info=(type(error), error, error.__traceback__))

    native = ()
    if native_reader is not None and source.media_type == "application/pdf":
        try:
            native = prepare_native_table_grids(source, page, region, reader=native_reader)
            candidates.extend(native)
        except (ValueError, OSError, RuntimeError) as error:
            issue("native_structure_failed", "structure", error=error)
    selected, backend = native, "native" if native else "none"
    try_visual = not native or (len(native) == 1 and native[0].parse_status != "parsed")
    if len(native) > 1 and any(g.parse_status != "parsed" for g in native):
        issue("multiple_tables_need_separate_regions", "structure")
    if try_visual and visual_reader is not None:
        try:
            visual = prepare_visual_table_grid(page, region, reader=visual_reader)
            if visual is not None:
                candidates.append(visual)
                if not native or visual.parse_status == "parsed":
                    selected, backend = (visual,), "visual"
        except (ValueError, OSError, RuntimeError) as error:
            issue("visual_structure_failed", "structure", error=error)
    if configs.keys() - {g.grid_id for g in selected}:
        raise ValueError("Explicit table configuration does not match the selected grids")
    for grid in selected:
        config = configs.get(grid.grid_id, TableSchemaConfig())
        if ((config.header_row_count is not None and config.header_row_count > grid.row_count)
                or (config.row_key_column is not None and config.row_key_column >= grid.col_count)
                or any(col >= grid.col_count for col, _ in config.column_units)):
            raise ValueError("Explicit table configuration is outside the selected grid")
    needs_ocr = not selected or backend == "visual" or any(not g.cells for g in selected) or any(
        assess_native_text(c.raw_text).status != "usable" for g in selected for c in g.cells
    )
    if transcription is None and needs_ocr:
        if ocr is None:
            issue("ocr_unavailable", "ocr")
        else:
            try:
                transcription = transcribe_region(page, region, ocr=ocr, min_ocr_confidence=min_ocr_confidence)
            except (ValueError, OSError, RuntimeError) as error:
                issue("ocr_failed", "ocr", error=error)

    def image_only(grid_id: str, config: TableSchemaConfig, reason: str) -> TableRecord:
        """保留无可用网格的表格材料，行列为0，不制造可计算单元格。"""
        return TableRecord(f"{grid_id}:table", source.doc_id, source.build_id, (page.page_id,),
            (region.region_id,), (region.asset_id,), (), (), 0, 0, 0, None, config.title, config.unit_notes,
            "image_only", (reason,), transcription.ocr_lines if transcription is not None else ())

    tables = []
    for grid in selected:
        config = configs.get(grid.grid_id, TableSchemaConfig())
        try:
            if not grid.cells:
                raise ValueError("No physical table cells were recovered")
            if grid.asset_id != region.asset_id:
                raise ValueError("Grid image must match the saved region crop")
            table = build_table_record(source, page, region, grid, transcription=transcription,
                header_row_count=config.header_row_count, row_key_column=config.row_key_column,
                column_units=dict(config.column_units), title=config.title, unit_notes=config.unit_notes,
                min_ocr_confidence=min_ocr_confidence, min_line_overlap_ratio=min_line_overlap_ratio)
        except ValueError as error:
            issue("table_normalization_failed", "normalization", error=error, grid_id=grid.grid_id)
            table = image_only(grid.grid_id, config, "table_normalization_failed")
        tables.append(table)
    if not tables:
        issue("no_table_structure", "structure")
        tables.append(image_only(f"{region.region_id}:image-only", TableSchemaConfig(), "no_table_structure"))
    chunks, skipped = [], []
    for table in tables:
        grid_id = table.table_id.removesuffix(":table")
        if table.parse_status != "image_only":
            try:
                chunked = prepare_table_chunks(table, count_tokens=count_tokens, tokenizer_profile=tokenizer_profile,
                    max_tokens=max_tokens, max_rows=max_rows)
                chunks.extend(chunked.chunks)
                for start, end in chunked.skipped_ranges:
                    skipped.append((table.table_id, start, end))
                    issue("table_row_budget_exceeded", "chunking", grid_id=grid_id, detail=f"Rows [{start}, {end})")
            except ValueError as error:
                # 仅结构关系错误可退回截图；计数器错误不能被当作普通超限吞掉。
                if any(c.row_index < table.header_row_count < c.row_index + c.rowspan for c in table.cells):
                    issue("table_rows_not_representable", "chunking", error=error, grid_id=grid_id)
                else:
                    raise
        image = chunk_table_image(table, page, region, count_tokens=count_tokens,
            tokenizer_profile=tokenizer_profile, max_tokens=max_tokens,
            transcription=transcription if len(tables) == 1 else None, include_region_text=len(tables) == 1)
        if len(tables) > 1:
            image = replace(image, quality=tuple(sorted(set(image.quality) | {"shared_region_image"})))
        chunks.append(image)
    status = "image_only" if all(t.parse_status == "image_only" for t in tables) else (
        "partial" if skipped or any(t.parse_status != "parsed" for t in tables) else "parsed")
    return TablePreparationResult(region.region_id, tuple(tables), tuple(chunks), transcription,
        tuple(candidates), backend, status, "degraded" if any(p.severity == "error" for p in problems) else "succeeded",
        tuple(problems), tuple(skipped))


def suggest_table_continuations(tables: Sequence[TableRecord]) -> Tuple[TableContinuationCandidate, ...]:
    """提出具有明确续表线索的邻页候选，不拼接表格或修改原记录。

    Args:
        tables: 同一文档构建内的全部单页规范表格，可按任意顺序输入。

    Returns:
        当前表名含续表/continued线索、标题主体及列/单位结构一致时的
        邻页候选；多个前表均符合时全部标ambiguous。无明确线索不关联。

    Raises:
        ValueError: 文档构建、单页来源或表格标识不一致。
    """
    if not tables:
        return ()
    if len({t.table_id for t in tables}) != len(tables) or len({(t.doc_id, t.build_id) for t in tables}) != 1:
        raise ValueError("Continuation candidates require unique tables in one document build")
    marker = re.compile(r"续表|[（(]?\s*续\s*[)）]|\bcontinued\b", re.IGNORECASE)

    def page_number(table: TableRecord) -> int | None:
        """由已有格来源取唯一页码，无来源时不猜页码。"""
        if len(table.page_ids) != 1:
            raise ValueError("Continuation inputs must be single-page tables")
        refs = [ref for c in table.cells for ref in c.source_refs]
        if any((ref.doc_id, ref.build_id, ref.page_id) != (table.doc_id, table.build_id, table.page_ids[0])
               or type(ref.page_number) is not int or ref.page_number < 1 for ref in refs):
            raise ValueError("Continuation source references do not match the table")
        numbers = {ref.page_number for ref in refs}
        return next(iter(numbers)) if len(numbers) == 1 else None

    numbered = [(table, page_number(table)) for table in tables]
    result = []
    for current, number in numbered:
        if number is None or not current.title or not marker.search(current.title) or current.schema_status == "unresolved":
            continue
        base = marker.sub("", current.title).strip(" ()（）:：-—")
        if not base or not current.header_paths or not any(current.header_paths):
            continue
        previous = [t for t, p in numbered if p == number - 1 and t.title
            and marker.sub("", t.title).strip(" ()（）:：-—") == base
            and t.schema_status != "unresolved" and t.col_count == current.col_count
            and t.header_paths == current.header_paths and t.column_units == current.column_units
            and t.unit_notes == current.unit_notes and t.row_key_column == current.row_key_column]
        for table in sorted(previous, key=lambda t: t.table_id):
            result.append(TableContinuationCandidate(table.table_id, current.table_id,
                ("adjacent_pages", "explicit_continuation_title", "matching_headers_and_units"),
                "ambiguous" if len(previous) > 1 else "candidate"))
    return tuple(sorted(result, key=lambda candidate: (candidate.previous_table_id, candidate.next_table_id)))
