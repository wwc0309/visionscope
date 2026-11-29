"""将格内核对与表格语义配置分阶段处理，复用识别结果。

先关联OCR及局部质量，再选择配置并生成规范值。局部不确定性不
扩散到整张表，网格集合完整性与单个值的可用性分别记录。
"""

import math
from dataclasses import replace
from typing import Mapping, Tuple

from visionscope.domain.documents import TableGrid, PageRecord, RegionRecord, RegionTranscription, SourceFile
from visionscope.domain.evidence import DocumentSourceRef
from visionscope.domain.tables import CellRecord, TableRecord, TableSchemaEvidence
from visionscope.ingestion.quality import assess_native_text
from visionscope.ingestion.transcription import select_transcription_text
from visionscope.ingestion.table_values import normalize_table_value
from visionscope.ingestion.table_schema import suggest_table_schema


def _box_area(box: Tuple[float, float, float, float]) -> float:
    """检查显示归一化边框，返回正面积；无效时抛出ValueError。"""
    if len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
        raise ValueError("Table geometry must contain four finite numbers")
    l, t, r, b = box
    if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
        raise ValueError("Table geometry must be a valid normalized rectangle")
    return (r - l) * (b - t)


def _intersection(first, second) -> float:
    """接收两个有效矩形，返回交集面积。"""
    return max(0.0, min(first[2], second[2]) - max(first[0], second[0])) * max(
        0.0, min(first[3], second[3]) - max(first[1], second[1])
    )




def reconcile_table_cells(
    source: SourceFile, page: PageRecord, region: RegionRecord, grid: TableGrid, *,
    transcription: RegionTranscription | None = None,
    min_ocr_confidence: float = 0.7, min_line_overlap_ratio: float = 0.8,
) -> TableRecord:
    """只核对格内文字与结构，返回schema_status为unresolved的中间记录。

    Args:
        source: 已登记的文档与构建。
        page: 同一构建的页面。
        region: 已保存截图的同页表格区域。
        grid: 已检查网格，保留逐格问题和表级提示。
        transcription: 已有区域OCR，不在函数内重新识别。
        min_ocr_confidence: 非空OCR行质量门槛。
        min_line_overlap_ratio: OCR行归属某格所需面积比例。

    Returns:
        格身份、原文、OCR、选择状态及来源均已确定的中间记录；
        尚未应用表头、行键或单位，normalized_value为空。

    Raises:
        ValueError: 身份、配置、格范围或OCR字段不合法。
    """
    if (source.doc_id, source.build_id) != (page.doc_id, page.build_id):
        raise ValueError("Table source must match the page build")
    if region.page_id != page.page_id or grid.page_id != page.page_id or grid.region_id != region.region_id:
        raise ValueError("Table materials must refer to the same page and region")
    if region.region_type != "table" or grid.parse_status not in ("parsed", "partial"):
        raise ValueError("A checked table grid is required")
    if any(type(v) is not int or v < 1 for v in (grid.row_count, grid.col_count)):
        raise ValueError("Table dimensions must be positive integers")
    if grid.row_count * grid.col_count > 5000 or len(grid.cells) > 5000:
        raise ValueError("Table grid size is invalid")
    if type(min_line_overlap_ratio) not in (int, float) or not 0 < min_line_overlap_ratio <= 1:
        raise ValueError("Invalid OCR overlap threshold")
    if type(min_ocr_confidence) not in (int, float) or not 0 <= min_ocr_confidence <= 1:
        raise ValueError("Invalid OCR confidence threshold")
    _box_area(grid.bbox_norm)
    cells = sorted(grid.cells, key=lambda c: (c.row_index, c.col_index, c.bbox_norm, c.raw_text))
    slots = {}
    for index, cell in enumerate(cells):
        positions = (cell.row_index, cell.col_index, cell.rowspan, cell.colspan)
        if any(type(v) is not int for v in positions) or min(positions[:2]) < 0 or min(positions[2:]) < 1:
            raise ValueError("Cell positions and spans are invalid")
        if cell.row_index + cell.rowspan > grid.row_count or cell.col_index + cell.colspan > grid.col_count:
            raise ValueError("Cell span is outside the grid")
        _box_area(cell.bbox_norm)
        for row in range(cell.row_index, cell.row_index + cell.rowspan):
            for col in range(cell.col_index, cell.col_index + cell.colspan):
                slots.setdefault((row, col), []).append(index)
    warnings = set(grid.warnings)
    issues = set(grid.issues)
    for code in ("table_touches_region_boundary", "clipped_visual_cell"):
        if code in issues:
            issues.remove(code)
            warnings.add(code)
    coverage_bad = len(slots) != grid.row_count * grid.col_count or any(len(v) != 1 for v in slots.values())
    if coverage_bad:
        issues.add("invalid_grid_coverage")
    known_local = {"uncovered_grid_positions", "overlapping_cells", "invalid_visual_cell_geometry", "invalid_grid_coverage"}
    unknown_structure = bool(issues - known_local)
    # 没有位置依据的旧partial结果保持保守，不能假设错误只影响某一格。
    if grid.parse_status == "partial" and not grid.issues and not any(c.issues for c in cells):
        unknown_structure = True
        issues.add("unlocated_structure_issue")
    cell_issues = [set(c.issues) for c in cells]
    for owners in slots.values():
        if len(owners) > 1:
            for index in owners:
                cell_issues[index].add("overlapping_cell")
    if unknown_structure:
        for local in cell_issues:
            local.add("unlocated_structure_issue")
    lines = transcription.ocr_lines if transcription is not None else ()
    if transcription is not None and transcription.region_id != region.region_id:
        raise ValueError("OCR transcription must belong to the table region")
    if len({line.line_index for line in lines}) != len(lines):
        raise ValueError("OCR line identities must be unique")
    if any(type(line.line_index) is not int or line.line_index < 0 or not isinstance(line.text, str)
           or type(line.confidence) not in (int, float) or not 0 <= line.confidence <= 1 for line in lines):
        raise ValueError("OCR line identity, text or confidence is invalid")
    assigned = [[] for _ in cells]
    unassigned = []
    for line in lines:
        area = _box_area(line.bbox_norm)
        overlaps = [_intersection(line.bbox_norm, c.bbox_norm) for c in cells]
        matches = [i for i, overlap in enumerate(overlaps) if overlap > 0 and
                   (overlap / area >= min_line_overlap_ratio or math.isclose(overlap / area, min_line_overlap_ratio, rel_tol=1e-9))]
        if len(matches) == 1:
            assigned[matches[0]].append(line)
        else:
            unassigned.append(line)
            if line.text.strip() and _intersection(line.bbox_norm, grid.bbox_norm) > 0:
                issues.add("ocr_not_uniquely_assigned")
                for i, overlap in enumerate(overlaps):
                    if overlap > 0:
                        cell_issues[i].add("ocr_not_uniquely_assigned")
    table_id = f"{grid.grid_id}:table"
    records = []
    for index, cell in enumerate(cells):
        assigned[index].sort(key=lambda line: (line.bbox_norm[1], line.bbox_norm[0], line.line_index))
        choice = select_transcription_text(cell.raw_text, (assess_native_text(cell.raw_text),), tuple(assigned[index]),
                                           min_ocr_confidence=min_ocr_confidence)
        if "ocr_not_uniquely_assigned" in cell_issues[index]:
            choice = replace(choice, status="review", selected_text=None, selected_source=None,
                             reason_codes=choice.reason_codes + ("ocr_not_uniquely_assigned",))
        cell_id = f"{table_id}:cell:{index + 1}"
        reference = DocumentSourceRef(source.doc_id, source.build_id, page.page_id, page.page_number,
                                      cell.bbox_norm, region.region_id, table_id, cell_id)
        raw = choice.selected_text if choice.selected_text is not None else cell.raw_text
        records.append(CellRecord(cell_id, table_id, cell.row_index, cell.col_index, cell.rowspan, cell.colspan,
            "unassigned", (), None, raw, cell.raw_text, tuple(assigned[index]), choice, None, None,
            "review" if cell_issues[index] else choice.status if choice.status in {"conflict", "review"} else "text" if raw.strip() else "missing",
            (reference,), issues=tuple(sorted(cell_issues[index]))))
    incomplete = coverage_bad or bool(issues) or "table_touches_region_boundary" in warnings or any(cell_issues)
    return TableRecord(table_id, source.doc_id, source.build_id, (page.page_id,), (region.region_id,),
        (grid.asset_id,), tuple(records), (), grid.row_count, grid.col_count, 0, None, None, (),
        "partial", tuple(sorted(issues | {"header_range_unspecified"})), tuple(unassigned),
        raw_html=grid.raw_html, structure_score=grid.structure_score, warnings=tuple(sorted(warnings)),
        completeness="uncertain" if incomplete else "complete")


def finalize_table_record(
    draft: TableRecord, *, header_row_count: int, row_key_column: int | None = None,
    column_units: Mapping[int, str] | None = None, title: str | None = None,
    unit_notes: Tuple[str, ...] = (), schema_status: str = "explicit",
    schema_evidence: Tuple[TableSchemaEvidence, ...] = (), schema_issues: Tuple[str, ...] = (),
) -> TableRecord:
    """在已核对材料上应用配置，不重复匹配OCR或核对文字。

    Args:
        draft: reconcile_table_cells返回的中间记录。
        header_row_count: 顶部表头行数，0表示未确定。
        row_key_column: 明确的行标签列，可为空。
        column_units: 明确的列单位，不执行换算。
        title: 有依据的表名。
        unit_notes: 原单位及口径说明。
        schema_status: explicit、heuristic或unresolved，记录配置采用方式。
        schema_evidence: 配置候选的格级依据。
        schema_issues: 配置尚待解决的问题。

    Returns:
        复用格身份、转录和来源的最终记录。只规范化关系明确且自身
        无阻断问题的数值；表格完整性仍由completeness单独表达。

    Raises:
        ValueError: 传入已完成记录或配置范围/状态无效。
    """
    if any(c.role != "unassigned" for c in draft.cells):
        raise ValueError("Finalization requires reconciled, unassigned cells")
    if type(header_row_count) is not int or not 0 <= header_row_count <= draft.row_count:
        raise ValueError("header_row_count is outside the grid")
    if row_key_column is not None and (type(row_key_column) is not int or not 0 <= row_key_column < draft.col_count):
        raise ValueError("row_key_column is outside the grid")
    if schema_status not in {"explicit", "heuristic", "unresolved"}:
        raise ValueError("Invalid schema status")
    units = dict(column_units or {})
    if any(type(c) is not int or not 0 <= c < draft.col_count or not isinstance(u, str) or not u.strip() for c, u in units.items()):
        raise ValueError("Invalid column units")
    units = {c: u.strip() for c, u in units.items()}
    issues = (set(draft.issues) - {"header_range_unspecified"}) | set(schema_issues)
    if not header_row_count:
        issues.add("header_range_unspecified")
        schema_status = "unresolved"
    slots = {}
    for index, cell in enumerate(draft.cells):
        for row in range(cell.row_index, cell.row_index + cell.rowspan):
            for col in range(cell.col_index, cell.col_index + cell.colspan):
                slots.setdefault((row, col), []).append(index)
    paths, invalid_headers = [], set()
    for col in range(draft.col_count):
        path, seen = [], set()
        for row in range(header_row_count):
            owners = slots.get((row, col), [])
            if len(owners) != 1:
                invalid_headers.add(col)
                issues.add("header_ambiguous")
                continue
            cell = draft.cells[owners[0]]
            if cell.issues or cell.selection.status in {"review", "conflict"} or cell.row_index + cell.rowspan > header_row_count:
                invalid_headers.add(col)
                issues.add("header_text_unavailable")
            elif cell.selection.selected_text and cell.cell_id not in seen:
                path.append(" ".join(cell.selection.selected_text.split()))
                seen.add(cell.cell_id)
        if header_row_count and not path and col != row_key_column:
            invalid_headers.add(col)
            issues.add("header_text_missing")
        paths.append(tuple(path))
    records = []
    for cell in draft.cells:
        columns = range(cell.col_index, cell.col_index + cell.colspan)
        role = "header" if cell.row_index < header_row_count else "row_key" if row_key_column in columns else "data"
        headers = {paths[col] for col in columns}
        declared = {units.get(col) for col in columns}
        declared_unit = next(iter(declared)) if len(declared) == 1 else None
        key, key_bad = None, False
        if row_key_column is not None and role != "header":
            owners = slots.get((cell.row_index, row_key_column), [])
            if len(owners) == 1:
                key_cell = draft.cells[owners[0]]
                key = key_cell.selection.selected_text
                key_bad = bool(key_cell.issues) or not key
            else:
                key_bad = True
        context_bad = role == "data" and (not header_row_count or any(col in invalid_headers for col in columns)
                                          or len(headers) > 1 or len(declared) > 1 or key_bad)
        own_bad = bool(cell.issues) or (role == "header" and cell.row_index + cell.rowspan > header_row_count)
        value, unit = None, declared_unit
        raw = cell.selection.selected_text if cell.selection.selected_text is not None else cell.native_text
        status = "text" if raw.strip() else "missing"
        if cell.selection.status in {"review", "conflict"}:
            status = cell.selection.status
        elif own_bad or context_bad:
            status = "review"
        elif role == "data":
            value, unit, status = normalize_table_value(raw, declared_unit)
        if status in {"review", "conflict", "unknown"}:
            issues.add("cell_" + status)
        if context_bad:
            issues.add("cell_context_ambiguous")
        if status == "conflict" and cell.selection.status != "conflict":
            issues.add("unit_conflict")
        records.append(replace(cell, role=role, header_path=next(iter(headers)) if len(headers) == 1 else (),
            row_key=key, raw_text=raw, normalized_value=value, unit=unit, value_status=status, declared_unit=declared_unit))
    return replace(draft, cells=tuple(records), header_paths=tuple(paths), header_row_count=header_row_count,
        row_key_column=row_key_column, title=title, unit_notes=tuple(unit_notes), column_units=tuple(sorted(units.items())),
        parse_status="partial" if issues else "parsed", issues=tuple(sorted(issues)),
        schema_status=schema_status, schema_evidence=tuple(schema_evidence))


def build_table_record(
    source: SourceFile, page: PageRecord, region: RegionRecord, grid: TableGrid, *,
    transcription: RegionTranscription | None = None, header_row_count: int | None = None,
    row_key_column: int | None = None, column_units: Mapping[int, str] | None = None,
    title: str | None = None, unit_notes: Tuple[str, ...] = (),
    min_ocr_confidence: float = 0.7, min_line_overlap_ratio: float = 0.8,
) -> TableRecord:
    """一次核对后采用明确配置或无歧义规则候选，生成规范表格。

    Args:
        source: 同构建源文件。
        page: 所属页面。
        region: 同页表格区域。
        grid: 原生或视觉结构网格。
        transcription: 已有OCR结果。
        header_row_count: 明确配置优先；None启用候选，0保留未确定状态。
        row_key_column: 明确行标签列，未提供时可沿用无歧义候选。
        column_units: 明确单位覆盖候选，不据指标名称猜测。
        title: 有依据的表名。
        unit_notes: 单位和口径说明。
        min_ocr_confidence: OCR分数门槛。
        min_line_overlap_ratio: 格内OCR关联比例。

    Returns:
        规范表格及explicit/heuristic/unresolved配置状态和依据。
        review候选不自动采用，原始材料继续保留。

    Raises:
        ValueError: 材料或配置无效。
    """
    draft = reconcile_table_cells(source, page, region, grid, transcription=transcription,
        min_ocr_confidence=min_ocr_confidence, min_line_overlap_ratio=min_line_overlap_ratio)
    evidence, schema_issues = (), ()
    status = "explicit"
    if header_row_count is None:
        proposal = suggest_table_schema(draft)
        evidence = proposal.evidence
        if proposal.status == "candidate":
            header_row_count, status = proposal.header_row_count, "heuristic"
            if row_key_column is None:
                row_key_column = proposal.row_key_column
            column_units = {**dict(proposal.column_units), **dict(column_units or {})}
        else:
            header_row_count, status, schema_issues = 0, "unresolved", proposal.issues
    return finalize_table_record(draft, header_row_count=header_row_count, row_key_column=row_key_column,
        column_units=column_units, title=title, unit_notes=unit_notes, schema_status=status,
        schema_evidence=evidence, schema_issues=schema_issues)
