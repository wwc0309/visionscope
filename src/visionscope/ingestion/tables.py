"""恢复并规范化文档表格的行列、跨格和表头关系。

接收解析器的表格结构与区域来源，输出规范表格和质量信息。
保留截图及不确定格值，查询时的查值和计算由表格工具负责。
"""

from dataclasses import replace
from typing import Tuple

from visionscope.domain.documents import NativeTableGrid, PageRecord, RegionRecord, SourceFile
from visionscope.domain.ports import NativeTableReader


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
        if type(grid.row_count) is not int or type(grid.col_count) is not int or min(grid.row_count, grid.col_count) < 1:
            raise ValueError("Table grid dimensions must be positive integers")
        if grid.row_count * grid.col_count > max_grid_slots or len(grid.cells) > max_grid_slots:
            raise ValueError("Table grid exceeds the configured size limit")
        occupied = set()
        issues = set(grid.issues)
        for cell in grid.cells:
            if any(type(value) is not int for value in (cell.row_index, cell.col_index, cell.rowspan, cell.colspan)):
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
        result.append(replace(grid, parse_status="partial" if issues else "parsed", issues=tuple(sorted(issues))))
    return tuple(result)
