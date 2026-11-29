"""从已核对的表格文字提出可追溯的表头、行标签和单位候选。

规则适用于顶部文字表头、下方数值数据的常见横排表。输出为配置
建议，不修改表格、不调用模型，不将启发式判断升级为已确认事实。
"""

import re
from decimal import Decimal
from typing import Tuple

from visionscope.domain.tables import CellRecord, TableRecord, TableSchemaEvidence, TableSchemaProposal
from visionscope.ingestion.table_values import normalize_table_value


_UNITS = frozenset({
    "%", "元", "千元", "万元", "亿元", "美元", "人民币元", "CNY", "RMB", "USD",
    "kg", "g", "mg", "t", "千克", "克", "吨", "mm", "cm", "m", "km",
    "毫米", "厘米", "米", "公里", "m²", "m³", "平方米", "立方米",
    "℃", "°C", "s", "ms", "h", "秒", "小时", "W", "kW", "MW", "V",
    "A", "Wh", "kWh", "lb", "lbs", "oz", "Hz", "kPa", "MPa", "人", "件", "台", "次",
})
_UNIT_SUFFIXES = tuple(sorted(_UNITS, key=lambda unit: (-len(unit), unit)))
_UNIT_MARKER = re.compile(r"(?:单位|\bunit)\s*[:：]\s*([^\s,，;；()（）]+)", re.IGNORECASE)
_UNIT_SUFFIX = re.compile(r"[（(]\s*([^()（）]+?)\s*[)）]\s*$|/\s*([^\s/]+)\s*$")
_STRUCTURE_ISSUES = {"invalid_grid_coverage", "unlocated_structure_issue"}


def _number(text: str) -> Decimal | None:
    """接收格内文字，按共用数值规则返回数值或None，仅用于模式识别。"""
    unit = next((u for u in _UNIT_SUFFIXES if text.strip().endswith(u)), None)
    value, _, status = normalize_table_value(text, unit)
    return Decimal(value) if status == "value" else None


def _explicit_units(text: str) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """返回明确单位原文和未分类括号说明，不以换算支持决定是否保留。"""
    markers = [match.group(1).strip() for match in _UNIT_MARKER.finditer(text)]
    suffix = _UNIT_SUFFIX.search(text)
    values = markers + ([next(v for v in suffix.groups() if v is not None).strip()] if suffix else [])
    return tuple(sorted(set(markers) | {v for v in values if v in _UNITS})), tuple(sorted({v for v in values if v not in _UNITS and v not in markers}))


def suggest_table_schema(
    table: TableRecord, *, max_header_rows: int = 3, min_body_rows: int = 2,
) -> TableSchemaProposal:
    """根据格内已选文字提出表格配置及可复核依据。

    Args:
        table: 格内文字已核对的中间或最终表格记录。
        max_header_rows: 候选顶部表头最多行数，默认3。
        min_body_rows: 边界后连续含数值数据的最少行数，默认2。

    Returns:
        同表配置建议。文字顶部到数值行的转换提供表头候选；唯一且
        非空不重复的文本列提供行标签候选；明确表头单位提供列单位。
        纯文本表、年份边界、坏结构或文字未核对时保留未确定状态。
        不调用OCR、不修改输入，也不自动将建议用于计算。

    Raises:
        ValueError: 配置、表格尺寸、格位置或标识无效。
    """
    if any(type(v) is not int or v < 1 for v in (max_header_rows, min_body_rows)):
        raise ValueError("Header and body limits must be positive integers")
    if any(type(v) is not int or v < 1 for v in (table.row_count, table.col_count)):
        raise ValueError("Table dimensions must be positive integers")
    if table.row_count * table.col_count > 5000 or len(table.cells) > 5000:
        raise ValueError("Table exceeds the schema analysis limit")
    if len({cell.cell_id for cell in table.cells}) != len(table.cells):
        raise ValueError("Table cell identities must be unique")
    issues, evidence = set(), []
    slots = {}
    for cell in table.cells:
        if cell.table_id != table.table_id:
            raise ValueError("Schema cells must belong to the table")
        positions = (cell.row_index, cell.col_index, cell.rowspan, cell.colspan)
        if any(type(v) is not int for v in positions) or min(positions[:2]) < 0 or min(positions[2:]) < 1:
            raise ValueError("Cell positions and spans are invalid")
        if cell.row_index + cell.rowspan > table.row_count or cell.col_index + cell.colspan > table.col_count:
            raise ValueError("Cell span is outside the table")
        for row in range(cell.row_index, cell.row_index + cell.rowspan):
            for col in range(cell.col_index, cell.col_index + cell.colspan):
                if (row, col) in slots:
                    issues.add("schema_grid_unreliable")
                slots[row, col] = cell
    if len(slots) != table.row_count * table.col_count or _STRUCTURE_ISSUES.intersection(table.issues):
        issues.add("schema_grid_unreliable")
    if issues:
        return TableSchemaProposal(table.table_id, None, None, (), (), tuple(sorted(issues)), "unresolved")

    texts = {cell.cell_id: cell.selection.selected_text for cell in table.cells}
    # 只使用已选文字，不从冲突情况下保留的raw_text回填推断材料。
    numbers = {cell.cell_id: _number(text) if text and text.strip() and not cell.issues else None for cell in table.cells
               for text in (texts[cell.cell_id],)}
    numeric_rows = [any(numbers[slots[row, col].cell_id] is not None for col in range(table.col_count))
                    for row in range(table.row_count)]
    first_numeric = next((row for row, found in enumerate(numeric_rows) if found), None)
    header_rows = None
    if first_numeric is None:
        issues.add("numeric_body_not_found")
    elif first_numeric == 0:
        issues.add("numeric_header_or_headerless_table")
    elif first_numeric > max_header_rows:
        issues.add("header_range_exceeds_limit")
    elif first_numeric + min_body_rows > table.row_count or not all(numeric_rows[first_numeric:first_numeric + min_body_rows]):
        issues.add("insufficient_body_pattern")
    else:
        header_cells = [c for c in table.cells if c.row_index < first_numeric]
        boundary_cells = {slots[first_numeric, col].cell_id: slots[first_numeric, col] for col in range(table.col_count)}
        boundary_numbers = [numbers[c.cell_id] for c in boundary_cells.values() if numbers[c.cell_id] is not None]
        year_cue = any(re.search(r"年份|年度|\byears?\b", texts[c.cell_id] or "", re.IGNORECASE) for c in header_cells + list(boundary_cells.values()))
        year_like = year_cue and len(boundary_numbers) >= 2 and all(v == v.to_integral_value() and 1900 <= v <= 2100 for v in boundary_numbers)
        if year_like:
            issues.add("numeric_year_header_ambiguous")
        elif any(c.row_index + c.rowspan > first_numeric for c in header_cells):
            issues.add("header_span_crosses_boundary")
        elif any(c.issues or (texts[c.cell_id] is None and c.selection.status != "empty") for c in header_cells):
            issues.add("header_text_unavailable")
        elif not any(texts[c.cell_id] and texts[c.cell_id].strip() for c in header_cells):
            issues.add("header_text_missing")
        else:
            header_rows = first_numeric
            evidence.append(TableSchemaEvidence("header_row_count", str(header_rows),
                tuple(c.cell_id for c in header_cells) + tuple(boundary_cells), "text_prefix_then_numeric_rows"))
            if any(c.colspan == table.col_count for c in header_cells):
                issues.add("full_width_header_or_preface")

    if header_rows is None:
        return TableSchemaProposal(table.table_id, None, None, (), tuple(evidence), tuple(sorted(issues)), "unresolved")
    key_candidates = []
    for col in range(table.col_count):
        body = [slots[row, col] for row in range(header_rows, table.row_count)]
        labels = [" ".join((texts[c.cell_id] or "").split()) for c in body]
        if (all(labels) and len(set(labels)) == len(labels)
                and all(not c.issues and numbers[c.cell_id] is None and normalize_table_value(label, None)[2] == "text"
                        for c, label in zip(body, labels))):
            key_candidates.append(col)
    row_key = key_candidates[0] if len(key_candidates) == 1 else None
    if row_key is None:
        issues.add("row_key_ambiguous" if key_candidates else "row_key_not_found")
    else:
        evidence.append(TableSchemaEvidence("row_key_column", str(row_key),
            tuple(slots[row, row_key].cell_id for row in range(header_rows, table.row_count)), "unique_nonempty_text_column"))

    unit_candidates = {}
    for cell in table.cells:
        if cell.row_index >= header_rows or not texts[cell.cell_id]:
            continue
        units, unsupported = _explicit_units(texts[cell.cell_id])
        if unsupported:
            issues.add("unit_or_note_unresolved")
            for literal in unsupported:
                evidence.append(TableSchemaEvidence("header_annotation", literal, (cell.cell_id,), "unclassified_header_suffix"))
        for col in range(cell.col_index, cell.col_index + cell.colspan):
            if col == row_key or not any(numbers[slots[row, col].cell_id] is not None for row in range(header_rows, table.row_count)):
                continue
            for unit in units:
                unit_candidates.setdefault(col, []).append((unit, cell))
    column_units = []
    for col, candidates in sorted(unit_candidates.items()):
        # 同列出现不同单位时保留冲突，不以表头层级或文字顺序静默覆盖。
        units = {unit for unit, _ in candidates}
        for unit, cell in candidates:
            evidence.append(TableSchemaEvidence("column_unit", f"{col}:{unit}", (cell.cell_id,), "explicit_header_unit"))
        if len(units) != 1:
            issues.add("column_unit_conflict")
        else:
            column_units.append((col, next(iter(units))))
    return TableSchemaProposal(table.table_id, header_rows, row_key, tuple(column_units),
        tuple(evidence), tuple(sorted(issues)), "review" if issues else "candidate")
